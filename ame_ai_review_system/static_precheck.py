"""Static analysis pre-check for PR review Circuit Breaker.

pr_review.sh の前段で pre-commit を実行し、1件でもエラーが
あれば非ゼロで終了する。AIレビューの無駄な起動をスキップする (Circuit Breaker)。

CI (ci.yml) と同じ pre-commit フックを使用することで、Gate 1 と CI のチェック内容を
完全に同期させる。

`language: system` のフックが要求する実行ファイルがランナーに無い場合は、指摘ではなく
ランナー環境の不足として扱う。該当フックを pre-commit の `SKIP` で除外してから残りを実行し、
指摘が残らなければ「一部スキップしたが指摘は無い」と判定する (Issue #177)。

終了コード (CLI 利用時): 0=指摘なし / 1=指摘あり / 2=環境要因で一部スキップ。
ライブラリとして使う場合は `run_precheck` の `PrecheckResult` (`ok` / `missing_tools`) を見る。

使い方:
    python3 static_precheck.py --files file1.py file2.sh ...
    python3 static_precheck.py --files-from-stdin < files.txt
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from . import paths

_TIMEOUT_SECONDS = 300

# Issue #177: 「指摘は無いが一部フックは環境不足で未実行」を 0 (合格) / 1 (指摘あり) と
# 区別する。同じ扱いにすると呼び出し側が AI レビューごとスキップしてしまう。
ENV_MISSING_EXIT_CODE = 2

# 不在フックを除外して再実行する回数。1 ラウンドで見つかる数は高々フック数だが、
# 収束しない設定に備えて上限を置く。
_MAX_SKIP_ROUNDS = 10

_MISSING_EXE_RE = re.compile(r"Executable `([^`]+)` not found")
# `- hook id:` でフック失敗ブロックを分割する。ブロック内のメタ行 (exit code /
# duration / 出力本文) の種類に依存せず、失敗理由だけを見るための区切り。
_BLOCK_SPLIT_RE = re.compile(r"^- hook id:\s*", re.MULTILINE)


@dataclass(frozen=True)
class PrecheckResult:
    """pre-commit 実行結果と、環境不足で除外したフックの記録."""

    ok: bool
    detail: str = ""
    missing_tools: tuple[str, ...] = ()
    skipped_hooks: tuple[str, ...] = ()


def missing_executables(output: str) -> tuple[str, ...]:
    """pre-commit の出力から、ランナーに無かった実行ファイル名を返す."""
    return tuple(dict.fromkeys(_MISSING_EXE_RE.findall(output)))


def _failure_blocks(output: str) -> list[str]:
    """`- hook id:` ごとに区切ったフック失敗ブロックを返す (先頭は hook id)."""
    return [chunk for chunk in _BLOCK_SPLIT_RE.split(output)[1:] if chunk.strip()]


def missing_hook_ids(output: str) -> tuple[str, ...]:
    """実行ファイル不在を報告したフックの id を、出力に現れた順で返す."""
    hooks: list[str] = []
    for block in _failure_blocks(output):
        if not _MISSING_EXE_RE.search(block):
            continue
        hook_id = block.split(maxsplit=1)[0]
        if hook_id and hook_id not in hooks:
            hooks.append(hook_id)
    return tuple(hooks)


def _missing_tool_only(output: str) -> bool:
    """出力の失敗理由が実行ファイル不在だけで構成されているか判定する.

    フック id を特定できない出力でも、不在以外の兆候 (本物の指摘やクラッシュ) が
    混ざっていれば環境要因と決めつけず、Circuit Breaker の失敗として扱う。
    """
    blocks = _failure_blocks(output)
    if blocks:
        # ブロック単位で見るので、pre-commit が増やすメタ行には左右されない。
        return all(_MISSING_EXE_RE.search(block) for block in blocks)
    # ブロックが無い出力は、不在報告行だけで構成されている場合に限り環境要因。
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return bool(lines) and all(_MISSING_EXE_RE.search(line) for line in lines)


def _run_precommit(
    files: list[str],
    cwd: str,
    skip: tuple[str, ...],
) -> tuple[bool, str]:
    if not files:
        return True, ""

    env = os.environ.copy()
    if skip:
        # pre-commit の `SKIP` はフック id のカンマ区切り。CLI には同一機能のオプションが
        # 無いため env で渡し、外側が設定した SKIP は尊重して連結する。
        existing = os.environ.get("SKIP", "")
        env["SKIP"] = ",".join(part for part in (existing, *skip) if part)

    try:
        result = subprocess.run(
            ["pre-commit", "run", "--files", *files],
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_SECONDS,
            cwd=cwd,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    except FileNotFoundError:
        print(
            "[static-precheck] 'pre-commit' skipped (tool not found).",
            file=sys.stderr,
        )
        return True, ""
    except subprocess.TimeoutExpired:
        print("[static-precheck] 'pre-commit' timed out.", file=sys.stderr)
        return True, ""

    if result.returncode != 0:
        detail = (result.stdout + result.stderr).strip()
        return False, detail
    return True, ""


def run_precheck(files: list[str], cwd: str) -> PrecheckResult:
    """pre-commit を実行し、環境不足のフックを除外して指摘だけを判定する."""
    if not files:
        return PrecheckResult(ok=True)
    if shutil.which("pre-commit") is None:
        # pre-commit 本体の不在も環境要因。合格扱いにすると、何も検査していないのに
        # Circuit Breaker が通ったように見えてしまう。
        return PrecheckResult(
            ok=True,
            detail="pre-commit not found on PATH",
            missing_tools=("pre-commit",),
        )
    skipped: list[str] = []
    tools: list[str] = []
    detail = ""
    missing_detail = ""
    for _ in range(_MAX_SKIP_ROUNDS):
        passed, detail = _run_precommit(files, cwd, tuple(skipped))
        round_tools = missing_executables(detail)
        if round_tools:
            # 不在の根拠になった出力を残す。呼び出し側はこれをログと PR 通知に使う。
            missing_detail = detail
        tools.extend(tool for tool in round_tools if tool not in tools)
        if passed:
            return PrecheckResult(
                ok=True,
                detail=missing_detail,
                missing_tools=tuple(tools),
                skipped_hooks=tuple(skipped),
            )
        new_hooks = [hook for hook in missing_hook_ids(detail) if hook not in skipped]
        if not new_hooks:
            if _missing_tool_only(detail):
                # 不在以外の失敗兆候が無い場合に限り、環境要因として続行する。
                return PrecheckResult(
                    ok=True,
                    detail=detail,
                    missing_tools=tuple(tools),
                    skipped_hooks=tuple(skipped),
                )
            # 実行ファイル不在の報告が無い、または不在以外の失敗が混在 = 実際の指摘。
            return PrecheckResult(
                ok=False,
                detail=detail,
                missing_tools=tuple(tools),
                skipped_hooks=tuple(skipped),
            )
        skipped.extend(new_hooks)

    # 上限まで収束しない以上、指摘として扱う (fail-closed)。
    return PrecheckResult(
        ok=False,
        detail=detail,
        missing_tools=tuple(tools),
        skipped_hooks=tuple(skipped),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Static analysis pre-check for PR review Circuit Breaker.",
    )
    parser.add_argument(
        "--files",
        nargs="*",
        default=[],
        help="変更ファイル一覧 (リポジトリルートからの相対パス)",
    )
    parser.add_argument(
        "--files-from-stdin",
        action="store_true",
        help="ファイル一覧を stdin から1行1ファイルで読み込む",
    )
    args = parser.parse_args(argv)

    files = [f for f in args.files if f.strip()]
    if args.files_from_stdin:
        files.extend(line.strip() for line in sys.stdin if line.strip())
    if not files:
        return 0

    proj_root = paths.project_root()
    result = run_precheck(files, str(proj_root))

    if not result.ok:
        print("[static-precheck] FAILED: pre-commit", file=sys.stderr)
        print(result.detail, file=sys.stderr)
        return 1

    if result.missing_tools:
        print(
            "[static-precheck] ENVIRONMENT: skipped hooks whose executables are "
            "missing: " + ", ".join(result.missing_tools),
            file=sys.stderr,
        )
        if result.detail:
            print(result.detail, file=sys.stderr)
        return ENV_MISSING_EXIT_CODE

    print("[static-precheck] All static checks passed.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
