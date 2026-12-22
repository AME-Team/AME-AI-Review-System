"""Bare repository mirrors and per-job git worktrees."""

from __future__ import annotations

import base64
import contextlib
import os
import shutil
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_GIT_TIMEOUT_SECONDS = 300.0


class WorkspaceError(RuntimeError):
    """Raised when preparing or cleaning a workspace fails."""


class WorkspaceManager:
    """Maintains one bare mirror per repository and detached worktrees per job."""

    def __init__(
        self, state_dir: Path, git_base_url: str = "https://github.com"
    ) -> None:
        """Create the mirror and worktree directories under state_dir."""
        self.state_dir = state_dir
        self.git_base_url = git_base_url.rstrip("/")
        self.repos_dir = state_dir / "repos"
        self.work_dir = state_dir / "work"
        self.repos_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def mirror_path(self, repo: str) -> Path:
        """Return the bare mirror path for owner/name."""
        owner, _, name = repo.partition("/")
        return self.repos_dir / owner / f"{name}.git"

    @staticmethod
    def _auth_env(token: str) -> dict[str, str]:
        # Pass the token as a git config env var so it never lands in .git/config,
        # the remote URL, or process arguments.
        credential = base64.b64encode(f"x-access-token:{token}".encode()).decode(
            "ascii"
        )
        env = dict(os.environ)
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {credential}"
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        return env

    def _git(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        token: str | None = None,
        timeout: float = _GIT_TIMEOUT_SECONDS,
    ) -> None:
        env = self._auth_env(token) if token else dict(os.environ)
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=str(cwd) if cwd is not None else None,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            msg = f"git {' '.join(args)} failed to start: {exc}"
            raise WorkspaceError(msg) from exc
        if result.returncode != 0:
            detail = (result.stdout + result.stderr).strip()
            msg = f"git {' '.join(args)} failed: {detail}"
            raise WorkspaceError(msg)

    def ensure_mirror(self, repo: str, token: str | None = None) -> Path:
        """Create the bare mirror when missing and return its path."""
        mirror = self.mirror_path(repo)
        if (mirror / "HEAD").exists():
            return mirror
        mirror.parent.mkdir(parents=True, exist_ok=True)
        self._git(["init", "--bare", str(mirror)])
        self._git(
            ["remote", "add", "origin", f"{self.git_base_url}/{repo}.git"],
            cwd=mirror,
        )
        if token:
            self._git(
                [
                    "fetch",
                    "--prune",
                    "--no-tags",
                    "origin",
                    "+refs/heads/*:refs/remotes/origin/*",
                ],
                cwd=mirror,
                token=token,
            )
        return mirror

    def fetch_pr(
        self,
        repo: str,
        pr_number: int,
        base_ref: str,
        token: str,
    ) -> Path:
        """Fetch the base branch and the pull request head ref."""
        mirror = self.ensure_mirror(repo, token)
        self._git(
            [
                "fetch",
                "--prune",
                "--no-tags",
                "origin",
                f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}",
                f"+refs/pull/{pr_number}/head:refs/remotes/origin/pr/{pr_number}",
            ],
            cwd=mirror,
            token=token,
        )
        return mirror

    def create_worktree(
        self,
        repo: str,
        pr_number: int,
        head_sha: str,
        token: str,
        *,
        job_id: int,
    ) -> Path:
        """Create a detached worktree at the PR head commit."""
        mirror = self.mirror_path(repo)
        if not (mirror / "HEAD").exists():
            msg = f"mirror not prepared: {mirror}"
            raise WorkspaceError(msg)
        safe_name = repo.replace("/", "__")
        worktree = self.work_dir / f"{safe_name}__pr{pr_number}__job{job_id}"
        if worktree.exists():
            shutil.rmtree(worktree, ignore_errors=True)
        revision = head_sha or f"refs/remotes/origin/pr/{pr_number}"
        self._git(
            ["worktree", "add", "--detach", "--force", str(worktree), revision],
            cwd=mirror,
            token=token,
        )
        return worktree

    def remove_worktree(self, repo: str, worktree: Path) -> None:
        """Remove a job worktree and prune mirror metadata."""
        mirror = self.mirror_path(repo)
        if (mirror / "HEAD").exists():
            try:
                self._git(
                    ["worktree", "remove", "--force", str(worktree)],
                    cwd=mirror,
                )
            except WorkspaceError:
                shutil.rmtree(worktree, ignore_errors=True)
            with contextlib.suppress(WorkspaceError):
                self._git(["worktree", "prune"], cwd=mirror)
        else:
            shutil.rmtree(worktree, ignore_errors=True)
