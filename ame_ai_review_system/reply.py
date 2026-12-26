"""PR review reply: prompt builder and Claude output parser.

サブコマンド:
  build <pr_number> <thread_id>   スレッドの親コメント + 返信一覧 + diff からプロンプトを
                                    stdout へ出力する。
                                    対応不要なスレッドは空文字を出力して exit 0。
  parse <claude_out_path>          Claude の JSON 出力から {"body": "..."} を
                                    stdout へ出力する。
  pending <pr_number>              返信待ちスレッドの id を JSON 配列で stdout へ。
                                    条件: @<reviewer_name> 宛て最新 mention 後に
                                          reviewer が未返信。
  stale-check <pr_number> <thread_id>  スレッドが stale-loop 状態か判定 (stale/ok)
  run <pr_number>                  全保留スレッドに返信を投稿するオーケストレーション
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, cast

from . import diff_truncate, engine, github_client, paths, review_config
from .stale_detect import LGTM_MARKER, is_lgtm_body, is_stale_thread

# LGTM テンプレートは stale_detect の LGTM_MARKER から構築し単一情報源にする (指摘対応)。
_DEFAULT_LGTM = f"対応確認しました。{LGTM_MARKER} Resolve してください。"

_HTTP_STATUS_OK = 200

_REVIEWS_PAGE_SIZE = 50

_REQUIRED_ARGS_BUILD = 4
_REQUIRED_ARGS_PARSE = 3
_REQUIRED_ARGS_PENDING = 3
_REQUIRED_ARGS_STALE_CHECK = 4
_REQUIRED_ARGS_RUN = 3
_MIN_ARGS = 2


# ============================================================================
# Thread comment fetching
# ============================================================================


def _get_thread_comments(
    api_url: str,
    repo: str,
    pr: str,
    token: str,
) -> list[dict[str, Any]]:
    """Return all inline review comments on the PR, flattened."""
    comments: list[dict[str, Any]] = []
    page = 1
    while True:
        page_data: list[dict[str, Any]] = github_client.http_request(
            "GET",
            f"{api_url}/repos/{repo}/pulls/{pr}"
            f"/comments?per_page={_REVIEWS_PAGE_SIZE}&page={page}",
            token,
        )
        if not page_data:
            break
        comments.extend(page_data)
        if len(page_data) < _REVIEWS_PAGE_SIZE:
            break
        page += 1
    return comments


def _group_by_thread(comments: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """GitHub の in_reply_to_id に基づき、スレッド単位でコメントをグルーピングする.

    戻り値は {ルートコメント id: [ルート, *返信（created_at 昇順）]}。
    """
    threads: dict[int, list[dict[str, Any]]] = {
        int(c["id"]): [c] for c in comments if c.get("in_reply_to_id") is None
    }
    for c in comments:
        parent_id = c.get("in_reply_to_id")
        if parent_id is None:
            continue
        thread = threads.get(int(parent_id))
        if thread is not None:
            thread.append(c)
    for thread in threads.values():
        thread.sort(key=lambda x: x.get("created_at", ""))
    return threads


def _find_thread(
    comments: list[dict[str, Any]],
    thread_id: int,
) -> list[dict[str, Any]] | None:
    return _group_by_thread(comments).get(thread_id)


def _resolved_root_ids(pr_number: int, token: str) -> set[int]:
    """Resolve 済みスレッドに属するコメント databaseId 集合を GraphQL 経由で取得する."""
    resolved: set[int] = set()
    for thread in github_client.list_review_threads(pr_number, token):
        if not thread.get("isResolved"):
            continue
        for c in thread["comments"]["nodes"]:
            database_id = c.get("databaseId")
            if database_id is not None:
                resolved.add(int(database_id))
    return resolved


def _get_pr_diff(
    base_ref: str,
    api_url: str = "",
    repo: str = "",
    pr: str = "",
    token: str | None = None,
) -> str:
    """Get PR diff via GitHub content negotiation or git diff."""
    from . import diff_utils

    config = review_config.load_config()
    max_diff_lines = review_config.max_diff_lines(config)

    def _compress(raw: str) -> str:
        compacted = diff_utils.compact_diff(raw)
        filtered = review_config.filter_review_diff(compacted)
        if filtered.count("\n") <= max_diff_lines:
            return filtered
        # Issue #62: 共通モジュールで head+tail 保持し後方ファイルを可視化。
        return diff_truncate.truncate_diff(
            filtered,
            max_lines=max_diff_lines,
            strategy=review_config.diff_truncation_strategy(config),
            context_floor=review_config.diff_truncation_context_lines(config),
        )

    if api_url and repo and pr and token:
        try:
            raw = github_client.http_request(
                "GET",
                f"{api_url}/repos/{repo}/pulls/{pr}",
                token,
                accept="application/vnd.github.diff",
            )
        except RuntimeError:
            raw = None
        if raw:
            return _compress(raw)

    if not re.match(r"^[a-zA-Z0-9/_-]+$", base_ref):
        print(f"[get_pr_diff] Invalid base_ref: {base_ref!r}", file=sys.stderr)
        return ""
    try:
        result = subprocess.check_output(
            ["git", "diff", f"origin/{base_ref}...HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        try:
            result = subprocess.check_output(
                ["git", "diff", "HEAD~1"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            return ""
    return _compress(result)


# ============================================================================
# Pending threads
# ============================================================================


def _thread_root_is_reviewer(
    thread: list[dict[str, Any]], reviewer_logins: set[str]
) -> bool:
    """スレッドの起点コメントがレビュアーの指摘かどうかを返す."""
    if not thread:
        return False
    root_login = thread[0].get("user", {}).get("login", "")
    return root_login in reviewer_logins


def _select_reply(
    thread: list[dict[str, Any]], reviewer_name: str, reviewer_logins: set[str]
) -> dict[str, Any] | None:
    """再評価対象の返信を 1 件返す（対象が無ければ None）.

    レビュアーが起点のスレッドでは、メンションの有無に関わらず最新の開発者返信を
    対象にする (Issue #159)。メンションを付け忘れた返信が無言で無視されると、
    LGTM が付かないままスレッドが Resolve されて証跡が欠けるため。
    レビュアー以外が起点のスレッドでは、従来どおりメンション付き返信のみを対象にする。
    """
    replies = thread[1:]
    if not replies:
        return None

    if _thread_root_is_reviewer(thread, reviewer_logins):
        developer_replies = [
            r
            for r in replies
            if r.get("user", {}).get("login", "") not in reviewer_logins
        ]
        return developer_replies[-1] if developer_replies else None

    mention_replies = [
        r
        for r in replies
        if github_client.mentions_reviewer(r.get("body", ""), reviewer_name)
    ]
    return mention_replies[-1] if mention_replies else None


def _warn_reply_skipped(
    thread_id: int,
    thread: list[dict[str, Any]],
    reviewer_logins: set[str],
    *,
    emit_annotation: bool = False,
) -> None:
    """再評価しなかった理由を残す (Issue #159).

    Args:
        thread_id: 対象スレッドのルートコメント ID。
        thread: スレッドのコメント列。
        reviewer_logins: レビュアーの login 集合。
        emit_annotation: True なら ``::warning::`` を stdout にも出す。stdout が
            プロンプト出力（build 系サブコマンド）のときは付けない。
    """
    root_login = thread[0].get("user", {}).get("login", "") if thread else ""
    reason = (
        "スレッドの起点がレビュアーではないため、メンション付き返信だけを対象にします"
        if root_login not in reviewer_logins
        else "レビュアーの返信より新しい開発者返信がありません"
    )
    message = f"thread {thread_id}: 再評価をスキップしました ({reason})"
    if emit_annotation:
        # GitHub Actions は stdout の workflow command をアノテーションとして表示する。
        print(f"::warning::{message}", flush=True)
    print(f"[reply] WARNING: {message}", file=sys.stderr)


def _thread_is_pending(
    root_id: int,
    thread: list[dict[str, Any]] | None,
    resolved_ids: set[int],
    reviewer_name: str,
    reviewer_logins: set[str],
) -> bool:
    """1 スレッドが返信待ち状態かを判定する（_get_pending_threads と同一基準）."""
    if thread is None or root_id in resolved_ids:
        return False

    latest_reply = _select_reply(thread, reviewer_name, reviewer_logins)
    if latest_reply is None:
        return False

    latest_reply_time = latest_reply.get("created_at", "")
    reviewer_replied_after = any(
        r.get("user", {}).get("login") in reviewer_logins
        and r.get("created_at", "") > latest_reply_time
        for r in thread[1:]
    )
    return not reviewer_replied_after


def _get_pending_threads(
    api_url: str,
    repo: str,
    pr: str,
    token: str,
    reviewer_name: str,
) -> list[int]:
    """Return list of pending thread IDs (root comment IDs)."""
    comments = _get_thread_comments(api_url, repo, pr, token)
    threads = _group_by_thread(comments)
    resolved_ids = _resolved_root_ids(int(pr), token)
    reviewer_logins = github_client.reviewer_logins(
        api_url,
        token,
        reviewer_name,
    )

    return [
        root_id
        for root_id, thread in threads.items()
        if _thread_is_pending(
            root_id,
            thread,
            resolved_ids,
            reviewer_name,
            reviewer_logins,
        )
    ]


def _root_id_for_comment(
    comments: list[dict[str, Any]],
    comment_id: int,
) -> int | None:
    """トリガーコメントを含むスレッドのルートコメント ID を返す.

    対象が見つからない（PR 本文コメント等の非インライン）場合は None。
    """
    for root_id, thread in _group_by_thread(comments).items():
        if any(int(c["id"]) == comment_id for c in thread):
            return root_id
    return None


def _thread_still_pending(
    api_url: str,
    repo: str,
    pr: str,
    thread_id: int,
    token: str,
    reviewer_name: str,
) -> bool:
    """投稿直前用の保留再チェック。並走実行でレビュアーが返信済みなら False."""
    comments = _get_thread_comments(api_url, repo, pr, token)
    thread = _find_thread(comments, thread_id)
    resolved_ids = _resolved_root_ids(int(pr), token)
    reviewer_logins = github_client.reviewer_logins(
        api_url,
        token,
        reviewer_name,
    )
    return _thread_is_pending(
        thread_id,
        thread,
        resolved_ids,
        reviewer_name,
        reviewer_logins,
    )


# ============================================================================
# Commands: build, parse, pending, stale-check
# ============================================================================


def _cmd_build(pr: str, thread_id_str: str) -> None:
    api_url, repo = github_client.resolve_env()
    token = os.environ.get("REVIEWER_TOKEN", "")
    reviewer_name = os.environ.get("REVIEWER_NAME", "ame-ai-reviewer")
    base_ref = os.environ.get("BASE_REF", "main")

    thread_id = int(thread_id_str)
    comments = _get_thread_comments(api_url, repo, pr, token)

    thread = _find_thread(comments, thread_id)
    if thread is None:
        print(f"[build] thread {thread_id} not found", file=sys.stderr)
        return
    parent = thread[0]

    reviewer_logins = github_client.reviewer_logins(api_url, token, reviewer_name)
    selected = _select_reply(thread, reviewer_name, reviewer_logins)
    if selected is None:
        _warn_reply_skipped(thread_id, thread, reviewer_logins)
        return
    latest_reply = selected

    diff = _get_pr_diff(base_ref, api_url=api_url, repo=repo, pr=pr, token=token)

    prompt_lines = [
        f"あなたは厳格なコードレビュアー ({reviewer_name}) です。",
        "開発者があなたのレビューコメントに返信しました。",
        "実際の diff と返信内容を確認し、指摘した問題が本当に修正されているか判断してください。",
        "",
        "## 判断基準",
        "- diff を見て、指摘した問題が実際にコード上で修正されている → LGTM",
        "- diff に修正がなく返信だけ → 修正されているか慎重に確認する",
        "- LOW / INFO (🟢) の指摘は、理由の説明があれば対応不要でも LGTM",
        "- 修正が不十分または的外れ → 具体的に何が不足しているか指摘する",
        # Issue #83: diff に無いファイルの存在を捏造して同じ指摘を繰り返す
        # stale-loop を防ぐ。指摘は「diff で確認できる内容」に限定する。
        (
            "- diff や与えられたコンテキストから確認できないファイルの存在・非存在は断定しない。"
            "疑わしい場合は修正内容のみで判断する"
        ),
        "",
        "## 出力フォーマット（JSON のみ。前後に余計な文字は不要）",
        '{"lgtm": true, "reply": "返信本文（日本語）"}',
        "",
        f'LGTM の場合は reply = "{_DEFAULT_LGTM}"',
        "LGTM でない場合は reply に不足点を具体的に記載（どのファイルの何行目を直すべきか）",
        "",
        "=== 以下、動的コンテキスト（プロンプトキャッシュ境界） ===",
        "## 元のレビューコメント（あなたの指摘）",
        f"ファイル: {parent.get('path', '')}",
        parent.get("body", ""),
        "",
        "## 開発者の返信",
        latest_reply.get("body", ""),
    ]

    if diff:
        prompt_lines += [
            "",
            "## PR の diff（修正内容）",
            "```diff",
            diff,
            "```",
        ]
        # Issue #47: 除外した vendored パッケージが参照されている場合は存在を注記し、
        # 「モジュール不存在」という誤判定で LGTM を拒否しないようにする。
        review_config.append_reference_note(
            prompt_lines,
            [
                str(parent.get("body", "")),
                str(latest_reply.get("body", "")),
            ],
            diff,
        )

    print("\n".join(prompt_lines))


def _cmd_parse(claude_out_path: str) -> None:
    raw = pathlib.Path(claude_out_path).read_text(encoding="utf-8").strip()

    try:
        outer: Any = json.loads(raw)
        if (
            isinstance(outer, dict)
            and cast("str | None", cast("dict[str, Any]", outer).get("type"))
            == "result"
        ):
            result_val = cast("str | None", cast("dict[str, Any]", outer).get("result"))
            if isinstance(result_val, str):
                raw = result_val
    except json.JSONDecodeError:
        pass

    parsed = _extract_json(raw)
    if parsed is not None:
        reply_body = str(parsed.get("reply", _DEFAULT_LGTM))
    else:
        print(
            f"[parse] JSON extraction failed. Raw preview:\n{raw[:300]}",
            file=sys.stderr,
        )
        reply_body = _DEFAULT_LGTM

    print(json.dumps({"body": reply_body}))


def _cmd_pending(pr: str) -> None:
    api_url, repo = github_client.resolve_env()
    token = os.environ.get("REVIEWER_TOKEN", "")
    reviewer_name = os.environ.get("REVIEWER_NAME", "ame-ai-reviewer")

    pending = _get_pending_threads(api_url, repo, pr, token, reviewer_name)
    print(json.dumps(pending))


def _cmd_stale_check(pr: str, thread_id_str: str) -> None:
    api_url, repo = github_client.resolve_env()
    token = os.environ.get("REVIEWER_TOKEN", "")
    reviewer_name = os.environ.get("REVIEWER_NAME", "ame-ai-reviewer")

    thread_id = int(thread_id_str)
    comments = _get_thread_comments(api_url, repo, pr, token)

    thread = _find_thread(comments, thread_id)
    if thread is None:
        print("ok")
        return

    reviewer_logins = github_client.reviewer_logins(
        api_url,
        token,
        reviewer_name,
    )
    reviewer_replies = [
        str(c.get("body", ""))
        for c in thread[1:]
        if c.get("user", {}).get("login") in reviewer_logins
    ]

    if is_stale_thread(reviewer_replies):
        print("stale")
    else:
        print("ok")


# ============================================================================
# JSON extraction
# ============================================================================


def _extract_json(raw: str) -> dict[str, Any] | None:
    """Extract first valid JSON object from raw string using multiple strategies."""
    # Strategy 1: ```json or ``` code fence
    m = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", raw)
    if m:
        try:
            return cast("dict[str, Any]", json.loads(m.group(1).strip()))
        except json.JSONDecodeError:
            pass

    # Strategy 2: brace-depth tracking for outermost {...}
    depth = 0
    start_idx = -1
    for i, ch in enumerate(raw):
        if ch == "{":
            if depth == 0:
                start_idx = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start_idx != -1:
                try:
                    return cast("dict[str, Any]", json.loads(raw[start_idx : i + 1]))
                except json.JSONDecodeError:
                    start_idx = -1
    return None


# ============================================================================
# Run command (orchestration from pr_review_reply.sh)
# ============================================================================


def _post_reply(
    api_url: str,
    repo: str,
    pr_number: int,
    thread_id: int,
    token: str,
    body: str,
) -> int:
    """Post a reply to a review thread. Returns HTTP status code."""
    url = f"{api_url}/repos/{repo}/pulls/{pr_number}/comments/{thread_id}/replies"
    try:
        github_client.http_request("POST", url, token, body={"body": body})
    except RuntimeError as e:
        print(f"[reply] Failed to post reply: {e}", file=sys.stderr)
        return 0
    else:
        return _HTTP_STATUS_OK


def _run_engine(
    prompt: str,
    *,
    show_info: bool = True,
    timeout: float = 600.0,
) -> tuple[int, str]:
    """Run engine.py with prompt, return (exit_code, stdout)."""
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix="_prompt.txt",
        delete=False,
        encoding="utf-8",
    ) as pf:
        pf.write(prompt)
        prompt_file = pf.name

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix="_out.txt",
        delete=False,
        encoding="utf-8",
    ) as of:
        out_file = of.name

    err_file = out_file + ".err"

    # Issue #40: Gate 2 のエンジン情報バナー表示フラグを子プロセスへ注入する。
    engine_env = dict(os.environ)
    for secret_key in (
        "REVIEWER_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_PAT_TOKEN",
        "AME_JOB_TOKEN",
    ):
        engine_env.pop(secret_key, None)
    engine.apply_engine_info_env(engine_env, show_info=show_info)

    try:
        with (
            pathlib.Path(prompt_file).open("r", encoding="utf-8") as pfi,
            pathlib.Path(out_file).open("w", encoding="utf-8") as fout,
            pathlib.Path(err_file).open("w", encoding="utf-8") as efi,
        ):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ame_ai_review_system.engine",
                    "--role",
                    "reply",
                ],
                stdin=pfi,
                stdout=fout,
                stderr=efi,
                env=engine_env,
                timeout=timeout,
                check=False,
            )
        engine_exit = proc.returncode

        stdout = pathlib.Path(out_file).read_text(encoding="utf-8")
        stderr = pathlib.Path(err_file).read_text(encoding="utf-8")

        if stderr:
            print(f"[reply] Engine stderr: {stderr}", file=sys.stderr)

        return engine_exit, stdout
    finally:
        for f in (prompt_file, out_file, err_file):
            with contextlib.suppress(OSError):
                pathlib.Path(f).unlink()


def _check_stale(
    api_url: str,
    repo: str,
    pr: str,
    thread_id_str: str,
    token: str,
    reviewer_name: str,
) -> str:
    thread_id = int(thread_id_str)
    comments = _get_thread_comments(api_url, repo, pr, token)

    thread = _find_thread(comments, thread_id)
    if thread is None:
        return "ok"

    reviewer_logins = github_client.reviewer_logins(
        api_url,
        token,
        reviewer_name,
    )
    reviewer_replies = [
        str(c.get("body", ""))
        for c in thread[1:]
        if c.get("user", {}).get("login") in reviewer_logins
    ]

    if is_stale_thread(reviewer_replies):
        return "stale"
    return "ok"


def _build_prompt_for_thread(
    api_url: str,
    repo: str,
    pr: str,
    thread_id_str: str,
    token: str,
    reviewer_name: str,
    base_ref: str,
    *,
    emit_annotation: bool = False,
) -> str:
    thread_id = int(thread_id_str)
    comments = _get_thread_comments(api_url, repo, pr, token)

    thread = _find_thread(comments, thread_id)
    if thread is None:
        print(f"[reply] thread {thread_id} not found", file=sys.stderr)
        return ""
    parent = thread[0]

    reviewer_logins = github_client.reviewer_logins(api_url, token, reviewer_name)
    selected = _select_reply(thread, reviewer_name, reviewer_logins)
    if selected is None:
        _warn_reply_skipped(
            thread_id, thread, reviewer_logins, emit_annotation=emit_annotation
        )
        return ""
    latest_reply = selected

    diff = _get_pr_diff(base_ref, api_url=api_url, repo=repo, pr=pr, token=token)

    prompt_lines = [
        f"あなたは厳格なコードレビュアー ({reviewer_name}) です。",
        "開発者があなたのレビューコメントに返信しました。",
        "実際の diff と返信内容を確認し、指摘した問題が本当に修正されているか判断してください。",
        "",
        "## 判断基準",
        "- diff を見て、指摘した問題が実際にコード上で修正されている → LGTM",
        "- diff に修正がなく返信だけ → 修正されているか慎重に確認する",
        "- LOW / INFO (🟢) の指摘は、理由の説明があれば対応不要でも LGTM",
        "- 修正が不十分または的外れ → 具体的に何が不足しているか指摘する",
        # Issue #83: diff に無いファイルの存在を捏造して同じ指摘を繰り返す
        # stale-loop を防ぐ。指摘は「diff で確認できる内容」に限定する。
        (
            "- diff や与えられたコンテキストから確認できないファイルの存在・非存在は断定しない。"
            "疑わしい場合は修正内容のみで判断する"
        ),
        "",
        "## 出力フォーマット（JSON のみ。前後に余計な文字は不要）",
        '{"lgtm": true, "reply": "返信本文（日本語）"}',
        "",
        f'LGTM の場合は reply = "{_DEFAULT_LGTM}"',
        "LGTM でない場合は reply に不足点を具体的に記載（どのファイルの何行目を直すべきか）",
        "",
        "=== 以下、動的コンテキスト（プロンプトキャッシュ境界） ===",
        "## 元のレビューコメント（あなたの指摘）",
        f"ファイル: {parent.get('path', '')}",
        parent.get("body", ""),
        "",
        "## 開発者の返信",
        latest_reply.get("body", ""),
    ]

    if diff:
        prompt_lines += [
            "",
            "## PR の diff（修正内容）",
            "```diff",
            diff,
            "```",
        ]
        # Issue #47: 除外した vendored パッケージが参照されている場合は存在を注記し、
        # 「モジュール不存在」という誤判定で LGTM を拒否しないようにする。
        review_config.append_reference_note(
            prompt_lines,
            [
                str(parent.get("body", "")),
                str(latest_reply.get("body", "")),
            ],
            diff,
        )

    return "\n".join(prompt_lines)


def _process_thread(
    api_url: str,
    repo: str,
    pr_number: int,
    thread_id: int,
    token: str,
    reviewer_name: str,
    base_ref: str,
    *,
    show_info: bool = True,
) -> None:
    """1 スレッドへの LGTM / 追加指摘投稿を実行する."""
    if not _thread_still_pending(
        api_url, repo, str(pr_number), thread_id, token, reviewer_name
    ):
        print(f"[reply] Thread {thread_id} no longer pending, skip.")
        return

    stale_status = _check_stale(
        api_url,
        repo,
        str(pr_number),
        str(thread_id),
        token,
        reviewer_name,
    )
    if stale_status == "stale":
        print(f"[reply] Thread {thread_id} is in stale-loop. Forcing LGTM.")
        body = _DEFAULT_LGTM
    else:
        # Build prompt
        prompt = _build_prompt_for_thread(
            api_url,
            repo,
            str(pr_number),
            str(thread_id),
            token,
            reviewer_name,
            base_ref,
            emit_annotation=True,
        )

        if not prompt:
            print(f"[reply] Prompt empty for thread {thread_id}, skip.")
            return

        # Run engine
        # Issue #94: REVIEW_TIMEOUT_SECONDS (既定 600) を親プロセスへ反映する。
        engine_exit, engine_out = _run_engine(
            prompt,
            show_info=show_info,
            timeout=engine.resolve_timeout(),
        )

        if engine_exit != 0 or not engine_out.strip():
            print("[reply] Engine failed, using default LGTM.")
            body = (
                "⚠️ エンジンエラーにより自動 LGTM しています。内容を確認してください。"
            )
        else:
            # Parse output
            parsed = _extract_json(engine_out)
            if parsed:
                body = str(parsed.get("reply", _DEFAULT_LGTM))
            else:
                print(
                    f"[reply] JSON extraction failed: {engine_out[:300]}",
                    file=sys.stderr,
                )
                body = _DEFAULT_LGTM

    # 投稿直前の最新状態で並走実行による重複 LGTM を防ぐ (Issue #39)。
    # チェック〜投稿間の残存 TOCTOU 窓は許容する。同一 PR の並走を concurrency
    # で直列化しないのは、投稿遅延を避けるため (設計判断)。
    if not _thread_still_pending(
        api_url, repo, str(pr_number), thread_id, token, reviewer_name
    ):
        print(f"[reply] Thread {thread_id} already replied meanwhile, skip.")
        return

    status = _post_reply(api_url, repo, pr_number, thread_id, token, body)
    print(f"[reply] Thread {thread_id} → HTTP {status}.")


def _cmd_run(pr_number_str: str) -> None:
    api_url, repo = github_client.resolve_env()
    token = os.environ.get("REVIEWER_TOKEN", "")
    reviewer_name = os.environ.get("REVIEWER_NAME", "ame-ai-reviewer")
    base_ref = os.environ.get("BASE_REF", "main")
    pr_number = int(pr_number_str)

    if not token:
        print("[reply] ERROR: REVIEWER_TOKEN not set", file=sys.stderr)
        return

    trigger_comment_id = os.environ.get("TRIGGER_COMMENT_ID", "").strip()

    # Issue #40: Gate 2 の表示トグルは run 入口で一度だけ読み、スレッド処理へ渡す。
    show_info = review_config.config_bool(
        review_config.load_config(),
        "show_engine_info_gate2",
        default=True,
    )

    if trigger_comment_id:
        # スコープモード: トリガーとなったインライン返信のスレッドだけに返信する (Issue #39)
        print(f"[reply] Scoped to trigger comment {trigger_comment_id}...")
        if not trigger_comment_id.isdigit():
            print(
                f"[reply] WARNING: Invalid TRIGGER_COMMENT_ID '{trigger_comment_id}', skip.",
                file=sys.stderr,
            )
            print("[reply] Done.")
            return
        comments = _get_thread_comments(api_url, repo, str(pr_number), token)
        root_id = _root_id_for_comment(comments, int(trigger_comment_id))
        if root_id is None:
            print(
                f"[reply] Trigger comment {trigger_comment_id} is not in an inline "
                "review thread, skip.",
                file=sys.stderr,
            )
            print("[reply] Done.")
            return
        # 保留判定は _process_thread 冒頭の _thread_still_pending に一本化し、
        # ここでの二重チェックによる API 重複を避ける (指摘対応)。
        print(f"[reply] Processing thread {root_id}...")
        _process_thread(
            api_url,
            repo,
            pr_number,
            root_id,
            token,
            reviewer_name,
            base_ref,
            show_info=show_info,
        )
    else:
        # レガシーモード: TRIGGER_COMMENT_ID 未設定時は全保留スレッドへ返信 (手動実行専用)。
        # CI 経路は常にスコープモードのため、ここは API の N+1 再取得を許容する。
        # スレッド毎に最新状態を再確認するのは投稿前の正確性 (並走対策) を優先するため。
        print(f"[reply] Scanning PR #{pr_number} for pending reply threads...")
        pending = _get_pending_threads(
            api_url,
            repo,
            str(pr_number),
            token,
            reviewer_name,
        )
        pending_count = len(pending)

        if pending_count == 0:
            print("[reply] No pending threads, done.")
            return

        print(f"[reply] {pending_count} thread(s) need reply.")

        for thread_id in pending:
            if not str(thread_id).isdigit():
                print(f"[reply] WARNING: Invalid THREAD_ID '{thread_id}', skip.")
                continue

            print(f"[reply] Processing thread {thread_id}...")
            _process_thread(
                api_url,
                repo,
                pr_number,
                thread_id,
                token,
                reviewer_name,
                base_ref,
                show_info=show_info,
            )

    print("[reply] Done.")


# ============================================================================
# Main entrypoint
# ============================================================================


def run_scoped_reply(pr_number: int) -> None:
    """Run reply handling for one pull request (used by the server job runner)."""
    _cmd_run(str(pr_number))


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv

    if len(argv) < _MIN_ARGS:
        sys.exit("Usage: reply.py build|parse|pending|stale-check|run ...")

    cmd = argv[1]
    if cmd == "build":
        if len(argv) < _REQUIRED_ARGS_BUILD:
            sys.exit("Usage: reply.py build <pr_number> <thread_id>")
        _cmd_build(argv[2], argv[3])
    elif cmd == "parse":
        if len(argv) < _REQUIRED_ARGS_PARSE:
            sys.exit("Usage: reply.py parse <claude_out_path>")
        _cmd_parse(argv[2])
    elif cmd == "pending":
        if len(argv) < _REQUIRED_ARGS_PENDING:
            sys.exit("Usage: reply.py pending <pr_number>")
        _cmd_pending(argv[2])
    elif cmd == "stale-check":
        if len(argv) < _REQUIRED_ARGS_STALE_CHECK:
            sys.exit("Usage: reply.py stale-check <pr_number> <thread_id>")
        _cmd_stale_check(argv[2], argv[3])
    elif cmd == "run":
        if len(argv) < _REQUIRED_ARGS_RUN:
            sys.exit("Usage: reply.py run <pr_number>")
        _cmd_run(argv[2])
    else:
        sys.exit(f"Unknown command: {cmd}")

    return 0


# ============================================================================
# Merge-time guard: LGTM 未取得スレッドの検出 (Issue #159)
# ============================================================================

STATE_LGTM = "lgtm"
STATE_AWAITING = "awaiting"
STATE_UNANSWERED = "unanswered"

_STATE_LABELS = {
    STATE_LGTM: "LGTM 済み",
    STATE_AWAITING: "LGTM 待ち",
    STATE_UNANSWERED: "未返信",
}


@dataclass(frozen=True)
class ThreadState:
    """1 レビュースレッドの判定結果.

    Attributes:
        root_id: スレッドの起点コメント ID。
        path: 指摘対象のファイルパス。
        line: 指摘対象の行 (不明なら None)。
        state: ``lgtm`` / ``awaiting`` / ``unanswered`` のいずれか。
        resolved: GitHub 上で Resolve 済みかどうか (情報表示用)。
    """

    root_id: int
    path: str
    line: int | None
    state: str
    resolved: bool

    @property
    def pending(self) -> bool:
        """LGTM が付いていない（= マージ前に解消すべき）スレッドか."""
        return self.state != STATE_LGTM


def _classify_thread(
    thread: list[dict[str, Any]], reviewer_name: str, reviewer_logins: set[str]
) -> str:
    """スレッドが LGTM 済みか、返信待ちかを判定する."""
    latest_reply = _select_reply(thread, reviewer_name, reviewer_logins)
    if latest_reply is None:
        return STATE_UNANSWERED
    # 承認は「最新のレビュアー判定」だけで決める。LGTM の後に開発者がお礼を返しても
    # 承認は取り消さない。逆に LGTM の後にレビュアーが追加指摘を出したら未承認に戻る。
    # WHY: 会話だけの返信で未承認に戻すと、ガードが常に失敗してマージを塞ぐ。LGTM 後の
    # 追加コミットは新しい SHA として扱われ、/request-review の新しいラウンドで審査される
    # （スレッド単位の承認はそのラウンドの指摘に対する判定であるため）。
    reviewer_replies = sorted(
        (r for r in thread[1:] if r.get("user", {}).get("login") in reviewer_logins),
        key=lambda r: r.get("created_at", ""),
    )
    if not reviewer_replies:
        return STATE_AWAITING
    last_verdict = reviewer_replies[-1]
    return (
        STATE_LGTM
        if is_lgtm_body(str(last_verdict.get("body", "")))
        else STATE_AWAITING
    )


def evaluate_threads(
    api_url: str, repo: str, pr: str, token: str, reviewer_name: str
) -> list[ThreadState]:
    """PR のレビュースレッドを評価して状態の一覧を返す.

    レビュアーが起点のスレッドだけを対象にする。Resolve 済みでも LGTM が無ければ
    未承認として扱う（Resolve 操作だけでは承認の証跡にならないため）。

    Args:
        api_url: GitHub API のベース URL。
        repo: ``owner/name`` 形式のリポジトリ。
        pr: プルリクエスト番号。
        token: API トークン。
        reviewer_name: レビュアー名 (既定 ``ame-ai-reviewer``)。

    Returns:
        レビュースレッドの状態一覧。
    """
    comments = _get_thread_comments(api_url, repo, pr, token)
    threads = _group_by_thread(comments)
    resolved_ids = _resolved_root_ids(int(pr), token)
    reviewer_logins = github_client.reviewer_logins(api_url, token, reviewer_name)

    states: list[ThreadState] = []
    for root_id, thread in threads.items():
        if not _thread_root_is_reviewer(thread, reviewer_logins):
            continue
        states.append(
            ThreadState(
                root_id=root_id,
                path=str(thread[0].get("path", "")),
                line=thread[0].get("line"),
                state=_classify_thread(thread, reviewer_name, reviewer_logins),
                resolved=root_id in resolved_ids,
            )
        )
    return states


def cmd_check_threads(pr: str) -> int:
    """``check-threads`` サブコマンド: 未 LGTM スレッドがあれば 1 を返す."""
    api_url, repo = github_client.resolve_env()
    # CI は REVIEWER_TOKEN / AME_AI_REVIEWER_TOKEN、ローカルは共通のトークンファイル
    # (github.token) か GITHUB_PAT_TOKEN を使う。解決できなければ明示的に失敗する。
    token: str | None = os.environ.get("REVIEWER_TOKEN") or os.environ.get(
        "AME_AI_REVIEWER_TOKEN", ""
    )
    if not token:
        try:
            token = github_client.get_token(
                str(paths.global_config_dir() / "github.token")
            )
        except RuntimeError:
            token = None
    reviewer_name = os.environ.get("REVIEWER_NAME", "ame-ai-reviewer")

    if not token:
        print(
            "[check-threads] ERROR: GitHub token not found "
            "(set REVIEWER_TOKEN / AME_AI_REVIEWER_TOKEN / GITHUB_PAT_TOKEN)",
            file=sys.stderr,
        )
        return 1

    states = evaluate_threads(api_url, repo, pr, token, reviewer_name)
    if not states:
        print("[check-threads] レビュースレッドはありません。")
        return 0

    for state in states:
        resolved = "resolved" if state.resolved else "open"
        print(
            f"[check-threads] {_STATE_LABELS[state.state]:<8} {resolved:<8} "
            f"{state.path}:{state.line} (thread {state.root_id})",
            file=sys.stderr,
        )

    pending = [state for state in states if state.pending]
    if pending:
        print(
            f"[check-threads] LGTM 未取得のスレッドが {len(pending)} 件あります。"
            "返信 → LGTM → Resolve の順で解消してください。",
            file=sys.stderr,
        )
        return 1

    print(f"[check-threads] 全 {len(states)} スレッドが LGTM 済みです。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
