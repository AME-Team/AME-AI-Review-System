"""Remove AME-AI-Review-System resources from target repositories.

v1.0 keeps every review resource on the server. This module scans the
repositories of an organization, removes the files and pre-commit hooks that
older versions generated, and optionally opens one cleanup pull request per
repository.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

MANAGED_DIRS = (".ame-review", ".claude/skills/review-round")
MANAGED_WORKFLOWS = (
    ".github/workflows/review_command.yml",
    ".github/workflows/review_reply.yml",
)
WORKFLOW_MARKERS = (
    "AME-AI-Review-System",
    "ame_ai_review_system",
    "review-command.yml",
    "review-reply.yml",
)
PRECOMMIT_MARKERS = (
    "ame_ai_review_system",
    "ai-precommit-review",
    "skip_guard",
    "post_commit_reset",
    "precommit_review",
)
CLEANUP_BRANCH = "chore/remove-ai-review-system"
API_PER_PAGE = 100
_REPO_BLOCK_RE = re.compile(r"^[ ]{0,4}-\s+repo:")
_TOP_KEY_RE = re.compile(r"^[A-Za-z_][\w-]*:")


class MigrateError(RuntimeError):
    """Raised when the migration cannot continue."""


def detect_managed_paths(repo_root: Path) -> list[str]:
    """Return repository-relative paths that belong to the review system."""
    managed = [rel for rel in MANAGED_DIRS if (repo_root / rel).exists()]
    for rel in MANAGED_WORKFLOWS:
        path = repo_root / rel
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                text = ""
            if any(marker in text for marker in WORKFLOW_MARKERS):
                managed.append(rel)
    vendored = repo_root / "ame_ai_review_system"
    if (vendored / "review_prompt.txt").is_file() and (
        vendored / "config.json"
    ).is_file():
        managed.append("ame_ai_review_system")
    return managed


def _split_hook_units(block: list[str]) -> tuple[list[str], list[list[str]]]:
    """Split a local repo block into header lines and per-hook line groups."""
    header: list[str] = []
    units: list[list[str]] = []
    pending_comments: list[str] = []
    current: list[str] | None = None
    hook_re = re.compile(r"^\s+-\s+id:")
    for line in block:
        if hook_re.match(line):
            if current is not None:
                units.append(current)
            current = [*pending_comments, line]
            pending_comments = []
        elif current is not None:
            current.append(line)
        elif line.lstrip().startswith("#"):
            pending_comments.append(line)
        else:
            header.extend(pending_comments)
            pending_comments = []
            header.append(line)
    if pending_comments:
        if current is not None:
            current.extend(pending_comments)
        else:
            header.extend(pending_comments)
    if current is not None:
        units.append(current)
    return header, units


def prune_precommit_config(text: str) -> str | None:
    """Remove review-system hook entries from .pre-commit-config.yaml.

    Only hooks that reference the review system are removed; unrelated hooks
    in the same ``repo: local`` block (for example markdownlint or textlint)
    are preserved. Returns the pruned content, or None when no hooks remain.
    """
    lines = text.splitlines(keepends=True)
    try:
        repos_index = next(
            i for i, line in enumerate(lines) if line.strip() == "repos:"
        )
    except StopIteration:
        return text
    start = repos_index + 1
    end = len(lines)
    for i in range(start, len(lines)):
        line = lines[i]
        if (
            line.strip()
            and not line.startswith((" ", "\t", "#"))
            and _TOP_KEY_RE.match(line)
        ):
            end = i
            break
    body = lines[start:end]
    blocks: list[list[str]] = []
    current: list[str] = []
    prefix: list[str] = []
    for line in body:
        if _REPO_BLOCK_RE.match(line):
            if current:
                blocks.append(current)
            current = [line]
        elif current:
            current.append(line)
        else:
            prefix.append(line)
    if current:
        blocks.append(current)

    kept: list[list[str]] = []
    for block in blocks:
        joined = "".join(block)
        if "repo: local" not in joined:
            if any(marker in joined for marker in PRECOMMIT_MARKERS):
                continue
            kept.append(block)
            continue
        header, units = _split_hook_units(block)
        kept_units = [
            unit
            for unit in units
            if not any(marker in "".join(unit) for marker in PRECOMMIT_MARKERS)
        ]
        if not kept_units:
            continue
        kept.append(header)
        kept.extend(kept_units)
    if not kept:
        return None
    new_lines = [*lines[:start], *prefix]
    for block in kept:
        new_lines.extend(block)
    new_lines.extend(lines[end:])
    return "".join(new_lines)


def _api_request(
    method: str,
    url: str,
    token: str,
    *,
    body: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", "ame-ai-review-system")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        msg = f"unsupported URL scheme for GitHub API request: {parsed.scheme!r}"
        raise MigrateError(msg)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        msg = f"GitHub API {method} {url} failed: HTTP {exc.code}: {detail}"
        raise MigrateError(msg) from exc
    except urllib.error.URLError as exc:
        msg = f"GitHub API {method} {url} failed: {exc}"
        raise MigrateError(msg) from exc
    return json.loads(raw) if raw.strip() else {}


def _git_env(token: str) -> dict[str, str]:
    credential = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    env = dict(os.environ)
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
    env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {credential}"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    token: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
            timeout=300.0,
            env=_git_env(token),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"git {' '.join(args)} failed to start: {exc}"
        raise MigrateError(msg) from exc
    if check and result.returncode != 0:
        detail = (result.stdout + result.stderr).strip()
        msg = f"git {' '.join(args)} failed: {detail}"
        raise MigrateError(msg)
    return result


class Migrator:
    """Scans and cleans repositories through the GitHub API and git."""

    def __init__(
        self,
        token: str,
        *,
        api_url: str = "https://api.github.com",
        git_base_url: str = "https://github.com",
    ) -> None:
        """Create a migrator authenticated with an operator token."""
        self.token = token
        self.api_url = api_url.rstrip("/")
        self.git_base_url = git_base_url.rstrip("/")

    def list_org_repos(self, org: str) -> list[dict[str, Any]]:
        """List all non-archived repositories of an organization."""
        repos: list[dict[str, Any]] = []
        page = 1
        while True:
            url = (
                f"{self.api_url}/orgs/{org}/repos"
                f"?per_page={API_PER_PAGE}&type=all&page={page}"
            )
            data = _api_request("GET", url, self.token)
            if not isinstance(data, list):
                break
            page_items = cast("list[dict[str, Any]]", data)
            repos.extend(page_items)
            if len(page_items) < API_PER_PAGE:
                break
            page += 1
        return [repo for repo in repos if not bool(repo.get("archived", False))]

    def process_repo(
        self,
        repo_name: str,
        *,
        default_branch: str,
        dry_run: bool = False,
        work_root: Path | None = None,
    ) -> dict[str, Any]:
        """Inspect one repository and optionally open a cleanup pull request."""
        root = Path(
            tempfile.mkdtemp(
                prefix="ame-migrate-",
                dir=str(work_root) if work_root is not None else None,
            )
        )
        clone_dir = root / "repo"
        report: dict[str, Any] = {
            "repo": repo_name,
            "branch": default_branch,
            "managed": [],
            "prune_precommit": False,
            "status": "clean",
        }
        try:
            clone_url = f"{self.git_base_url}/{repo_name}.git"
            _run_git(
                [
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    default_branch,
                    clone_url,
                    str(clone_dir),
                ],
                cwd=root,
                token=self.token,
            )
            pyproject = clone_dir / "pyproject.toml"
            if (
                pyproject.is_file()
                and 'name = "ame-ai-review-system"'
                in pyproject.read_text(encoding="utf-8")
            ):
                report["status"] = "skipped-system-repo"
                return report
            managed = detect_managed_paths(clone_dir)
            precommit_path = clone_dir / ".pre-commit-config.yaml"
            pruned: str | None = None
            prune_needed = False
            if precommit_path.is_file():
                original = precommit_path.read_text(encoding="utf-8")
                if any(marker in original for marker in PRECOMMIT_MARKERS):
                    pruned = prune_precommit_config(original)
                    prune_needed = True
            report["managed"] = managed
            report["prune_precommit"] = prune_needed
            if not managed and not prune_needed:
                return report
            if dry_run:
                report["status"] = "would-migrate"
                return report

            for rel in managed:
                target = clone_dir / rel
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink(missing_ok=True)
            if prune_needed:
                if pruned is None:
                    precommit_path.unlink(missing_ok=True)
                else:
                    precommit_path.write_text(pruned, encoding="utf-8")

            _run_git(
                [
                    "-c",
                    "user.name=AME AI Review System",
                    "-c",
                    "user.email=ame-ai-review@users.noreply.github.com",
                    "add",
                    "-A",
                ],
                cwd=clone_dir,
                token=self.token,
            )
            diff = _run_git(
                ["diff", "--cached", "--name-only"], cwd=clone_dir, token=self.token
            )
            if not diff.stdout.strip():
                return report
            _run_git(
                [
                    "-c",
                    "user.name=AME AI Review System",
                    "-c",
                    "user.email=ame-ai-review@users.noreply.github.com",
                    "commit",
                    "-m",
                    "chore: remove AME AI Review System resources",
                ],
                cwd=clone_dir,
                token=self.token,
            )
            _run_git(
                [
                    "push",
                    "--force",
                    "origin",
                    f"HEAD:refs/heads/{CLEANUP_BRANCH}",
                ],
                cwd=clone_dir,
                token=self.token,
            )
            pr_url = self._create_pull_request(
                repo_name,
                base=default_branch,
                head=CLEANUP_BRANCH,
                managed=managed,
                prune_precommit=prune_needed,
            )
            report["status"] = "pr-created" if pr_url else "pr-exists"
            report["pr_url"] = pr_url
            return report
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def _create_pull_request(
        self,
        repo_name: str,
        *,
        base: str,
        head: str,
        managed: list[str],
        prune_precommit: bool,
    ) -> str | None:
        lines = [
            "AME-AI-Review-System v1.0 では、レビューは常駐サーバが行うため、",
            "リポジトリ内の導入資材は不要になりました。このPRで以下を撤去します。",
            "",
        ]
        lines.extend(f"- `{path}`" for path in managed)
        if prune_precommit:
            lines.append("- `.pre-commit-config.yaml` から AI レビュー関連フックを削除")
        body = "\n".join(lines) + "\n"
        try:
            data = _api_request(
                "POST",
                f"{self.api_url}/repos/{repo_name}/pulls",
                self.token,
                body={
                    "title": "chore: remove AME AI Review System resources",
                    "head": head,
                    "base": base,
                    "body": body,
                },
            )
        except MigrateError as exc:
            if "HTTP 422" in str(exc):
                return None
            raise
        if isinstance(data, dict):
            return str(cast("dict[str, Any]", data).get("html_url", "")) or None
        return None
