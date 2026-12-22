"""Tests for workspace mirror and worktree handling."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ame_ai_review_system.server.workspaces import WorkspaceError, WorkspaceManager


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_origin(root: Path, repo: str = "AME-Team/demo") -> str:
    bare = root / f"{repo}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "--bare", str(bare))
    work = root / "seed"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "init")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "origin", "main")
    _git(work, "checkout", "-b", "feature")
    (work / "new.txt").write_text("feature\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "feature")
    _git(work, "push", "origin", "feature")
    sha = _git(work, "rev-parse", "HEAD")
    _git(bare, "update-ref", "refs/pull/1/head", sha)
    return sha


def test_fetch_and_worktree_lifecycle(tmp_path: Path) -> None:
    origin_root = tmp_path / "origin"
    sha = _make_origin(origin_root)
    manager = WorkspaceManager(tmp_path / "state", git_base_url=f"file://{origin_root}")
    manager.ensure_mirror("AME-Team/demo", token="dummy")
    assert manager.mirror_path("AME-Team/demo").is_dir()
    manager.fetch_pr("AME-Team/demo", 1, "main", token="dummy")
    worktree = manager.create_worktree(
        "AME-Team/demo", 1, sha, token="dummy", job_id=42
    )
    assert (worktree / "new.txt").read_text(encoding="utf-8") == "feature\n"
    assert (worktree / "README.md").is_file()
    manager.remove_worktree("AME-Team/demo", worktree)
    assert not worktree.exists()


def test_create_worktree_without_mirror_raises(tmp_path: Path) -> None:
    manager = WorkspaceManager(tmp_path / "state")
    with pytest.raises(WorkspaceError, match="mirror not prepared"):
        manager.create_worktree("AME-Team/demo", 1, "", token="x", job_id=1)
