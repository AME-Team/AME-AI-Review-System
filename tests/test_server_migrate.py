"""Tests for the v0.x resource removal helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ame_ai_review_system.server import migrate


def _repo_with_resources(root: Path) -> Path:
    (root / ".ame-review").mkdir(parents=True)
    (root / ".ame-review" / "config.json").write_text("{}", encoding="utf-8")
    (root / ".claude" / "skills" / "review-round").mkdir(parents=True)
    (root / ".claude" / "skills" / "review-round" / "SKILL.md").write_text(
        "x", encoding="utf-8"
    )
    wf = root / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "review_command.yml").write_text(
        "uses: AME-Team/AME-AI-Review-System/.github/workflows/review-command.yml@v0\n",
        encoding="utf-8",
    )
    (wf / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    (root / "ame_ai_review_system").mkdir()
    (root / "ame_ai_review_system" / "review_prompt.txt").write_text(
        "p", encoding="utf-8"
    )
    (root / "ame_ai_review_system" / "config.json").write_text("{}", encoding="utf-8")
    return root


def test_detect_managed_paths(tmp_path: Path) -> None:
    _repo_with_resources(tmp_path)
    managed = migrate.detect_managed_paths(tmp_path)
    assert ".ame-review" in managed
    assert ".claude/skills/review-round" in managed
    assert ".github/workflows/review_command.yml" in managed
    assert "ame_ai_review_system" in managed
    assert ".github/workflows/ci.yml" not in managed


def test_detect_managed_paths_ignores_user_workflow(tmp_path: Path) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "review_command.yml").write_text("name: custom\n", encoding="utf-8")
    assert migrate.detect_managed_paths(tmp_path) == []


def test_prune_precommit_config_keeps_unrelated_repos() -> None:
    text = """repos:
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v4.6.0
    hooks:
      - id: check-yaml
  - repo: local
    hooks:
      - id: ai-precommit-review
        entry: python3 -m ame_ai_review_system.precommit_review
      - id: ai-skip-guard
        entry: python3 -m ame_ai_review_system.skip_guard
"""
    pruned = migrate.prune_precommit_config(text)
    assert pruned is not None
    assert "check-yaml" in pruned
    assert "ai-precommit-review" not in pruned
    assert "ame_ai_review_system" not in pruned


def test_prune_precommit_config_returns_none_when_only_managed() -> None:
    text = """repos:
  - repo: local
    hooks:
      - id: ai-precommit-review
        entry: python3 -m ame_ai_review_system.precommit_review
"""
    assert migrate.prune_precommit_config(text) is None


def test_prune_precommit_config_without_markers_is_unchanged() -> None:
    text = "repos:\n  - repo: local\n    hooks:\n      - id: ruff\n"
    assert migrate.prune_precommit_config(text) == text


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def test_process_repo_dry_run_with_local_origin(tmp_path: Path) -> None:
    origin_root = tmp_path / "origin"
    bare = origin_root / "AME-Team" / "demo.git"
    bare.parent.mkdir(parents=True)
    _git(tmp_path, "init", "--bare", str(bare))
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "test@example.com")
    _git(seed, "config", "user.name", "Test")
    (seed / ".ame-review").mkdir()
    (seed / ".ame-review" / "config.json").write_text("{}", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "init")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "origin", "main")

    migrator = migrate.Migrator("dummy", git_base_url=f"file://{origin_root}")
    report = migrator.process_repo("AME-Team/demo", default_branch="main", dry_run=True)
    assert report["status"] == "would-migrate"
    assert ".ame-review" in report["managed"]
    assert report["prune_precommit"] is False


def test_process_repo_skips_the_review_system_repo_itself(tmp_path: Path) -> None:
    origin_root = tmp_path / "origin"
    bare = origin_root / "AME-Team" / "AME-AI-Review-System.git"
    bare.parent.mkdir(parents=True)
    _git(tmp_path, "init", "--bare", str(bare))
    seed = tmp_path / "seed2"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "test@example.com")
    _git(seed, "config", "user.name", "Test")
    (seed / "pyproject.toml").write_text(
        'name = "ame-ai-review-system"\n', encoding="utf-8"
    )
    (seed / "ame_ai_review_system").mkdir()
    (seed / "ame_ai_review_system" / "review_prompt.txt").write_text(
        "p", encoding="utf-8"
    )
    (seed / "ame_ai_review_system" / "config.json").write_text("{}", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "init")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "origin", "main")

    migrator = migrate.Migrator("dummy", git_base_url=f"file://{origin_root}")
    report = migrator.process_repo(
        "AME-Team/AME-AI-Review-System", default_branch="main", dry_run=True
    )
    assert report["status"] == "skipped-system-repo"
    assert report["managed"] == []


def test_prune_precommit_keeps_static_hooks_in_local_block() -> None:
    text = """repos:
  - repo: local
    hooks:
      # --- Markdown lint
      - id: markdownlint-cli2
        entry: ./node_modules/.bin/markdownlint-cli2 --fix
      # --- textlint
      - id: textlint
        entry: ./node_modules/.bin/textlint --fix
      # --- AI review skip guard
      - id: ai-skip-guard
        entry: python -m ame_ai_review_system.skip_guard
      # --- AI Code Review
      - id: ai-precommit-review
        entry: ./scripts/precommit-review.sh
"""
    pruned = migrate.prune_precommit_config(text)
    assert pruned is not None
    assert "id: markdownlint-cli2" in pruned
    assert "id: textlint" in pruned
    assert "ai-skip-guard" not in pruned
    assert "ai-precommit-review" not in pruned
