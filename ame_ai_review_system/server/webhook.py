"""GitHub webhook verification and event routing."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from ame_ai_review_system import github_client, review_config

if TYPE_CHECKING:
    from ame_ai_review_system.server.config import AppConfig, ServerConfig


def _empty_dict() -> dict[str, Any]:
    return {}


@dataclass(frozen=True)
class IncomingJob:
    """A job derived from a webhook event."""

    repo: str
    pr_number: int
    kind: str
    reviewer: str
    installation_id: int
    head_sha: str
    base_ref: str
    comment_id: int | None
    delivery_id: str
    dedupe_key: str
    payload: dict[str, Any] = field(default_factory=_empty_dict)


@dataclass(frozen=True)
class EventOutcome:
    """Result of parsing one webhook event."""

    jobs: tuple[IncomingJob, ...] = ()
    cancel_prs: tuple[tuple[str, int], ...] = ()
    ignored_reason: str | None = None


def _as_dict(value: object) -> dict[str, Any]:
    """Return value as a str-keyed dict, or an empty dict when it is not one."""
    if isinstance(value, dict):
        return cast("dict[str, Any]", value)
    return {}


def verify_signature(secret: str, payload: bytes, signature_header: str | None) -> bool:
    """Verify the X-Hub-Signature-256 HMAC of a webhook payload."""
    if not secret or not signature_header:
        return False
    expected = (
        "sha256="
        + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(expected, signature_header.strip())


def _is_bot_user(user: dict[str, Any]) -> bool:
    login = str(user.get("login", ""))
    return str(user.get("type", "")) == "Bot" or login.endswith("[bot]")


def _is_reviewer_user(user: dict[str, Any], reviewer: str) -> bool:
    login = str(user.get("login", ""))
    return login in {reviewer, github_client.bot_login(reviewer)}


def parse_event(
    event: str,
    payload: dict[str, Any],
    *,
    app: AppConfig,
    config: ServerConfig,
    delivery_id: str = "",
) -> EventOutcome:
    """Translate a GitHub webhook event into jobs or cancellations."""
    if event == "ping":
        return EventOutcome(ignored_reason="ping")

    repo_data = _as_dict(payload.get("repository"))
    if not repo_data:
        return EventOutcome(ignored_reason="no repository")
    repo = str(repo_data.get("full_name", ""))
    if not repo:
        return EventOutcome(ignored_reason="no repository full_name")
    if not config.is_repo_allowed(repo):
        return EventOutcome(ignored_reason=f"repository not allowed: {repo}")
    if not config.repo_enabled(repo):
        return EventOutcome(ignored_reason=f"repository disabled: {repo}")
    if bool(repo_data.get("archived", False)):
        return EventOutcome(ignored_reason=f"repository archived: {repo}")

    installation = _as_dict(payload.get("installation"))
    installation_id = int(installation.get("id", 0))
    if installation_id <= 0:
        return EventOutcome(ignored_reason="no installation id")

    reviewer = app.reviewer
    if event == "pull_request":
        return _parse_pull_request(
            payload,
            repo=repo,
            reviewer=reviewer,
            installation_id=installation_id,
            config=config,
            delivery_id=delivery_id,
        )
    if event == "issue_comment":
        return _parse_issue_comment(
            payload,
            repo=repo,
            reviewer=reviewer,
            installation_id=installation_id,
            delivery_id=delivery_id,
        )
    if event == "pull_request_review_comment":
        return _parse_review_comment(
            payload,
            repo=repo,
            reviewer=reviewer,
            installation_id=installation_id,
            delivery_id=delivery_id,
        )
    return EventOutcome(ignored_reason=f"unhandled event: {event}")


def _parse_pull_request(
    payload: dict[str, Any],
    *,
    repo: str,
    reviewer: str,
    installation_id: int,
    config: ServerConfig,
    delivery_id: str,
) -> EventOutcome:
    action = str(payload.get("action", ""))
    pr = _as_dict(payload.get("pull_request"))
    if not pr:
        return EventOutcome(ignored_reason="no pull_request")
    pr_number = int(pr.get("number", 0))
    if pr_number <= 0:
        return EventOutcome(ignored_reason="no pull request number")

    if action == "closed":
        return EventOutcome(cancel_prs=((repo, pr_number),))

    if action != "opened":
        return EventOutcome(ignored_reason=f"pull_request action ignored: {action}")
    if not config.auto_review_on_open():
        return EventOutcome(ignored_reason="auto review disabled")
    if bool(pr.get("draft", False)) and config.skip_draft():
        return EventOutcome(ignored_reason="draft pull request")
    head = _as_dict(pr.get("head"))
    head_repo_name = str(_as_dict(head.get("repo")).get("full_name", ""))
    if not config.allow_fork_prs() and head_repo_name != repo:
        return EventOutcome(ignored_reason="fork pull request")

    head_sha = str(head.get("sha", ""))
    base_ref = str(_as_dict(pr.get("base")).get("ref", "main"))
    dedupe_key = f"{repo}#{pr_number}#review#{reviewer}#sha:{head_sha}"
    job = IncomingJob(
        repo=repo,
        pr_number=pr_number,
        kind="review",
        reviewer=reviewer,
        installation_id=installation_id,
        head_sha=head_sha,
        base_ref=base_ref,
        comment_id=None,
        delivery_id=delivery_id,
        dedupe_key=dedupe_key,
        payload={"source": "auto"},
    )
    return EventOutcome(jobs=(job,))


def _parse_issue_comment(
    payload: dict[str, Any],
    *,
    repo: str,
    reviewer: str,
    installation_id: int,
    delivery_id: str,
) -> EventOutcome:
    if str(payload.get("action", "")) != "created":
        return EventOutcome(ignored_reason="issue_comment action ignored")
    issue = _as_dict(payload.get("issue"))
    if not issue or not issue.get("pull_request"):
        return EventOutcome(ignored_reason="not a pull request comment")
    comment = _as_dict(payload.get("comment"))
    if not comment:
        return EventOutcome(ignored_reason="no comment")
    user = _as_dict(comment.get("user"))
    if _is_bot_user(user) or _is_reviewer_user(user, reviewer):
        return EventOutcome(ignored_reason="comment by bot or reviewer")
    body = str(comment.get("body", ""))
    if not review_config.is_review_command(body):
        return EventOutcome(ignored_reason="not a review command")
    pr_number = int(issue.get("number", 0))
    if pr_number <= 0:
        return EventOutcome(ignored_reason="no pull request number")
    comment_id = int(comment.get("id", 0)) or None
    dedupe_key = f"{repo}#{pr_number}#review#{reviewer}#comment:{comment_id}"
    job = IncomingJob(
        repo=repo,
        pr_number=pr_number,
        kind="review",
        reviewer=reviewer,
        installation_id=installation_id,
        head_sha="",
        base_ref="main",
        comment_id=comment_id,
        delivery_id=delivery_id,
        dedupe_key=dedupe_key,
        payload={"source": "command"},
    )
    return EventOutcome(jobs=(job,))


def _parse_review_comment(
    payload: dict[str, Any],
    *,
    repo: str,
    reviewer: str,
    installation_id: int,
    delivery_id: str,
) -> EventOutcome:
    if str(payload.get("action", "")) != "created":
        return EventOutcome(ignored_reason="review comment action ignored")
    comment = _as_dict(payload.get("comment"))
    if not comment:
        return EventOutcome(ignored_reason="no comment")
    user = _as_dict(comment.get("user"))
    if _is_bot_user(user) or _is_reviewer_user(user, reviewer):
        return EventOutcome(ignored_reason="comment by bot or reviewer")
    body = str(comment.get("body", ""))
    if body.lstrip().startswith("/"):
        return EventOutcome(ignored_reason="slash command in review comment")
    if not github_client.mentions_reviewer(body, reviewer):
        return EventOutcome(ignored_reason="reviewer not mentioned")
    pr = _as_dict(payload.get("pull_request"))
    if not pr:
        return EventOutcome(ignored_reason="no pull_request")
    pr_number = int(pr.get("number", 0))
    comment_id = int(comment.get("id", 0))
    if pr_number <= 0 or comment_id <= 0:
        return EventOutcome(ignored_reason="missing pull request number or comment id")
    head_sha = str(pr.get("head", {}).get("sha", ""))
    base_ref = str(pr.get("base", {}).get("ref", "main"))
    dedupe_key = f"{repo}#{pr_number}#reply#{reviewer}#comment:{comment_id}"
    job = IncomingJob(
        repo=repo,
        pr_number=pr_number,
        kind="reply",
        reviewer=reviewer,
        installation_id=installation_id,
        head_sha=head_sha,
        base_ref=base_ref,
        comment_id=comment_id,
        delivery_id=delivery_id,
        dedupe_key=dedupe_key,
        payload={"source": "reply"},
    )
    return EventOutcome(jobs=(job,))
