"""Tests for webhook signature verification and event routing."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from ame_ai_review_system.server.config import AppConfig, ServerConfig
from ame_ai_review_system.server.webhook import parse_event, verify_signature

APP = AppConfig(app_id=1, reviewer="ame-ai-reviewer")
CONFIG = ServerConfig(orgs=("AME-Team",), apps=(APP,))


def _pr_event(action: str, **pr_overrides: Any) -> dict[str, Any]:
    pr: dict[str, Any] = {
        "number": 12,
        "draft": False,
        "head": {"sha": "a" * 40, "repo": {"full_name": "AME-Team/demo"}},
        "base": {"ref": "main"},
    }
    pr.update(pr_overrides)
    return {
        "action": action,
        "repository": {"full_name": "AME-Team/demo", "archived": False},
        "installation": {"id": 555},
        "pull_request": pr,
    }


def test_verify_signature() -> None:
    body = b'{"hello":"world"}'
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature("secret", body, sig)
    assert not verify_signature("wrong", body, sig)
    assert not verify_signature("secret", body, None)
    assert not verify_signature("secret", body, "sha256=deadbeef")


def test_pr_opened_enqueues_review() -> None:
    outcome = parse_event(
        "pull_request",
        _pr_event("opened"),
        app=APP,
        config=CONFIG,
        delivery_id="d1",
    )
    assert len(outcome.jobs) == 1
    job = outcome.jobs[0]
    assert job.kind == "review"
    assert job.repo == "AME-Team/demo"
    assert job.pr_number == 12
    assert job.reviewer == "ame-ai-reviewer"
    assert job.installation_id == 555
    assert job.head_sha == "a" * 40
    assert job.base_ref == "main"
    assert job.comment_id is None
    assert job.delivery_id == "d1"
    assert "sha:" in job.dedupe_key


def test_pr_opened_draft_is_skipped() -> None:
    outcome = parse_event(
        "pull_request", _pr_event("opened", draft=True), app=APP, config=CONFIG
    )
    assert outcome.jobs == ()
    assert outcome.ignored_reason == "draft pull request"


def test_pr_synchronize_is_not_auto_reviewed() -> None:
    outcome = parse_event(
        "pull_request", _pr_event("synchronize"), app=APP, config=CONFIG
    )
    assert outcome.jobs == ()
    assert outcome.ignored_reason is not None
    assert "synchronize" in outcome.ignored_reason


def test_pr_closed_cancels_jobs() -> None:
    outcome = parse_event("pull_request", _pr_event("closed"), app=APP, config=CONFIG)
    assert outcome.jobs == ()
    assert outcome.cancel_prs == (("AME-Team/demo", 12),)


def test_pr_archived_or_other_org_ignored() -> None:
    payload = _pr_event("opened")
    payload["repository"]["archived"] = True
    assert parse_event("pull_request", payload, app=APP, config=CONFIG).jobs == ()
    payload = _pr_event("opened")
    payload["repository"]["full_name"] = "other/demo"
    outcome = parse_event("pull_request", payload, app=APP, config=CONFIG)
    assert outcome.jobs == ()
    assert "not allowed" in (outcome.ignored_reason or "")


def test_repo_disabled_ignored() -> None:
    cfg = ServerConfig(
        orgs=("AME-Team",),
        apps=(APP,),
        repos={"AME-Team/demo": {"enabled": False}},
    )
    outcome = parse_event("pull_request", _pr_event("opened"), app=APP, config=cfg)
    assert outcome.jobs == ()
    assert "disabled" in (outcome.ignored_reason or "")


def test_auto_review_disabled_ignored() -> None:
    cfg = ServerConfig(
        orgs=("AME-Team",),
        apps=(APP,),
        review={"auto_review": {"on_open": False}},
    )
    outcome = parse_event("pull_request", _pr_event("opened"), app=APP, config=cfg)
    assert outcome.jobs == ()
    assert "disabled" in (outcome.ignored_reason or "")


def _issue_comment(
    body: str, user: str = "dev", user_type: str = "User"
) -> dict[str, Any]:
    return {
        "action": "created",
        "repository": {"full_name": "AME-Team/demo"},
        "installation": {"id": 555},
        "issue": {"number": 12, "pull_request": {"url": "x"}},
        "comment": {
            "id": 777,
            "body": body,
            "user": {"login": user, "type": user_type},
        },
    }


def test_issue_comment_review_command() -> None:
    outcome = parse_event(
        "issue_comment", _issue_comment("/request-review"), app=APP, config=CONFIG
    )
    assert len(outcome.jobs) == 1
    job = outcome.jobs[0]
    assert job.kind == "review"
    assert job.comment_id == 777
    assert "comment:777" in job.dedupe_key


def test_issue_comment_review_alias_with_argument() -> None:
    outcome = parse_event(
        "issue_comment", _issue_comment("/review please"), app=APP, config=CONFIG
    )
    assert len(outcome.jobs) == 1


def test_issue_comment_non_command_ignored() -> None:
    outcome = parse_event(
        "issue_comment", _issue_comment("looks good"), app=APP, config=CONFIG
    )
    assert outcome.jobs == ()


def test_issue_comment_from_bot_or_reviewer_ignored() -> None:
    assert (
        parse_event(
            "issue_comment",
            _issue_comment(
                "/request-review", user="ame-ai-reviewer[bot]", user_type="Bot"
            ),
            app=APP,
            config=CONFIG,
        ).jobs
        == ()
    )
    assert (
        parse_event(
            "issue_comment",
            _issue_comment("/request-review", user="ame-ai-reviewer"),
            app=APP,
            config=CONFIG,
        ).jobs
        == ()
    )


def test_issue_comment_on_issue_ignored() -> None:
    payload = _issue_comment("/request-review")
    payload["issue"] = {"number": 5}
    assert parse_event("issue_comment", payload, app=APP, config=CONFIG).jobs == ()


def _review_comment(
    body: str, user: str = "dev", user_type: str = "User"
) -> dict[str, Any]:
    return {
        "action": "created",
        "repository": {"full_name": "AME-Team/demo"},
        "installation": {"id": 555},
        "pull_request": {
            "number": 12,
            "head": {"sha": "b" * 40, "repo": {"full_name": "AME-Team/demo"}},
            "base": {"ref": "develop"},
        },
        "comment": {
            "id": 888,
            "body": body,
            "user": {"login": user, "type": user_type},
        },
    }


def test_review_comment_mention_enqueues_reply() -> None:
    outcome = parse_event(
        "pull_request_review_comment",
        _review_comment("@ame-ai-reviewer 修正しました"),
        app=APP,
        config=CONFIG,
    )
    assert len(outcome.jobs) == 1
    job = outcome.jobs[0]
    assert job.kind == "reply"
    assert job.comment_id == 888
    assert job.base_ref == "develop"
    assert job.head_sha == "b" * 40


def test_review_comment_requires_mention_and_skips_slash_and_bot() -> None:
    assert (
        parse_event(
            "pull_request_review_comment",
            _review_comment("fixed"),
            app=APP,
            config=CONFIG,
        ).jobs
        == ()
    )
    assert (
        parse_event(
            "pull_request_review_comment",
            _review_comment("/request-review @ame-ai-reviewer"),
            app=APP,
            config=CONFIG,
        ).jobs
        == ()
    )
    assert (
        parse_event(
            "pull_request_review_comment",
            _review_comment(
                "@ame-ai-reviewer hi", user="ame-ai-reviewer[bot]", user_type="Bot"
            ),
            app=APP,
            config=CONFIG,
        ).jobs
        == ()
    )


def test_ping_and_unknown_events_ignored() -> None:
    assert parse_event("ping", {}, app=APP, config=CONFIG).ignored_reason == "ping"
    outcome = parse_event(
        "push", {"repository": {"full_name": "AME-Team/demo"}}, app=APP, config=CONFIG
    )
    assert outcome.jobs == ()


def test_fork_pr_is_skipped_by_default() -> None:
    payload = _pr_event("opened")
    payload["pull_request"]["head"]["repo"]["full_name"] = "attacker/demo"
    outcome = parse_event("pull_request", payload, app=APP, config=CONFIG)
    assert outcome.jobs == ()
    assert outcome.ignored_reason == "fork pull request"


def test_fork_pr_can_be_allowed() -> None:
    cfg = ServerConfig(
        orgs=("AME-Team",),
        apps=(APP,),
        review={"auto_review": {"allow_fork_prs": True}},
    )
    payload = _pr_event("opened")
    payload["pull_request"]["head"]["repo"]["full_name"] = "attacker/demo"
    outcome = parse_event("pull_request", payload, app=APP, config=cfg)
    assert len(outcome.jobs) == 1
