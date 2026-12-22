"""Tests for worker helpers."""

from __future__ import annotations

from ame_ai_review_system.server.worker import is_fork_pr


def test_is_fork_pr() -> None:
    same = {"head": {"repo": {"full_name": "AME-Team/demo"}}}
    fork = {"head": {"repo": {"full_name": "attacker/demo"}}}
    deleted = {"head": {"repo": None}}
    assert not is_fork_pr(same, "AME-Team/demo")
    assert is_fork_pr(fork, "AME-Team/demo")
    assert is_fork_pr(deleted, "AME-Team/demo")
    assert is_fork_pr({}, "AME-Team/demo")
