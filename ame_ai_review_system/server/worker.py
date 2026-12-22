"""Job execution: workspace preparation and child-process runner."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ame_ai_review_system import github_client
from ame_ai_review_system.server.config import (
    AppConfig,
    ServerConfig,
    write_review_config,
)

if TYPE_CHECKING:
    from ame_ai_review_system.server.auth import GitHubAppAuth
    from ame_ai_review_system.server.store import Job, Store
    from ame_ai_review_system.server.workspaces import WorkspaceManager

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]

# Host environment keys that must not leak into a job (per-job values are set explicitly).
_STRIPPED_ENV_KEYS = (
    "REVIEW_ENGINE",
    "REVIEW_MODEL",
    "REPLY_MODEL",
    "REVIEW_THINKING",
    "REPLY_THINKING",
    "REVIEW_BUDGET_USD",
    "REPLY_BUDGET_USD",
    "REVIEW_TIMEOUT_SECONDS",
    "TRIGGER_COMMENT_ID",
    "AME_REVIEW_CONFIG",
    "AME_REVIEW_USER_CONFIG",
    "AME_REVIEW_GLOBAL_CONFIG",
    "AME_REVIEW_PROJECT_ROOT",
    "AME_REVIEW_PROMPT",
    "AME_JOB_KIND",
    "AME_PR_NUMBER",
    "AME_JOB_ID",
)


@dataclass(frozen=True)
class JobResult:
    """Outcome of one job execution."""

    status: str
    exit_code: int
    log_path: Path | None
    error: str | None = None


def _job_env(
    *,
    job: Job,
    config: ServerConfig,
    app: AppConfig,
    token: str,
    worktree: Path,
    review_config_path: Path,
    job_dir: Path,
    prompt_file: Path | None,
) -> dict[str, str]:
    env = {
        key: value for key, value in os.environ.items() if key not in _STRIPPED_ENV_KEYS
    }
    pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{_PACKAGE_ROOT}{os.pathsep}{pythonpath}" if pythonpath else str(_PACKAGE_ROOT)
    )
    env["GITHUB_REPOSITORY"] = job.repo
    env["GITHUB_API_URL"] = config.api_url
    env["GITHUB_GRAPHQL_URL"] = (
        "https://api.github.com/graphql"
        if config.api_url == "https://api.github.com"
        else f"{config.api_url}/graphql"
    )
    env["REVIEWER_NAME"] = app.reviewer
    env["REVIEWER_TOKEN"] = token
    env["BASE_REF"] = job.base_ref
    env["AME_REVIEW_PROJECT_ROOT"] = str(worktree)
    env["AME_REVIEW_CONFIG"] = str(review_config_path)
    env["AME_REVIEW_USER_CONFIG"] = str(job_dir / "no-user-config.json")
    env["AME_REVIEW_GLOBAL_CONFIG"] = str(job_dir / "no-global-config.json")
    env["AME_JOB_KIND"] = job.kind
    env["AME_JOB_ID"] = str(job.id)
    env["AME_PR_NUMBER"] = str(job.pr_number)
    if job.comment_id is not None:
        env["TRIGGER_COMMENT_ID"] = str(job.comment_id)
    if prompt_file is not None:
        env["AME_REVIEW_PROMPT"] = str(prompt_file)
    return env


def is_fork_pr(pr_data: dict[str, Any], repo: str) -> bool:
    """Return True when the pull request head comes from another repository."""
    head_raw = pr_data.get("head")
    head = cast("dict[str, Any]", head_raw) if isinstance(head_raw, dict) else {}
    head_repo_raw = head.get("repo")
    head_repo = (
        cast("dict[str, Any]", head_repo_raw) if isinstance(head_repo_raw, dict) else {}
    )
    return str(head_repo.get("full_name", "")) != repo


def execute_job(
    job: Job,
    *,
    config: ServerConfig,
    app: AppConfig,
    auth: GitHubAppAuth,
    store: Store,
    workspaces: WorkspaceManager,
) -> JobResult:
    """Prepare a workspace and run one job in a child process."""
    token = auth.installation_token(job.installation_id)
    pr_data = github_client.get_pull_request(
        config.api_url, job.repo, job.pr_number, token
    )
    if is_fork_pr(pr_data, job.repo) and not config.allow_fork_prs():
        return JobResult(
            status="skipped",
            exit_code=0,
            log_path=None,
            error="fork pull request",
        )
    if str(pr_data.get("state", "")) != "open":
        return JobResult(
            status="skipped",
            exit_code=0,
            log_path=None,
            error=f"pull request state is {pr_data.get('state')!r}",
        )
    head_raw = pr_data.get("head")
    base_raw = pr_data.get("base")
    head = cast("dict[str, Any]", head_raw) if isinstance(head_raw, dict) else {}
    base = cast("dict[str, Any]", base_raw) if isinstance(base_raw, dict) else {}
    head_sha = str(head.get("sha", ""))
    base_ref = str(base.get("ref", job.base_ref))
    if not head_sha:
        head_sha = job.head_sha
    store.update_pr_meta(job.id, head_sha=head_sha, base_ref=base_ref)

    workspaces.fetch_pr(job.repo, job.pr_number, base_ref, token)
    worktree = workspaces.create_worktree(
        job.repo, job.pr_number, head_sha, token, job_id=job.id
    )
    job_dir = config.state_dir / "jobs" / f"job-{job.id}"
    logs_dir = config.state_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"job-{job.id}.log"

    try:
        settings: dict[str, Any] = config.review_settings_for(job.repo)
        review_config_path = write_review_config(
            settings, job_dir / "review-config.json"
        )
        prompt_file = config.prompt_file_for(app, job.repo)
        env = _job_env(
            job=job,
            config=config,
            app=app,
            token=token,
            worktree=worktree,
            review_config_path=review_config_path,
            job_dir=job_dir,
            prompt_file=prompt_file,
        )
        timeout = float(config.workers.job_timeout_sec)
        with log_path.open("w", encoding="utf-8") as log_file:
            log_file.write(
                f"[server] job {job.id} {job.kind} {job.repo}#{job.pr_number} "
                f"reviewer={app.reviewer} head={head_sha}\n"
            )
            log_file.flush()
            try:
                completed = subprocess.run(
                    [sys.executable, "-m", "ame_ai_review_system.job_runner"],
                    cwd=str(worktree),
                    env=env,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                log_file.write(f"\n[server] job timed out after {timeout:.0f}s\n")
                return JobResult(
                    status="failed",
                    exit_code=124,
                    log_path=log_path,
                    error=f"job timed out after {timeout:.0f}s",
                )
        if completed.returncode == 0:
            return JobResult(status="done", exit_code=0, log_path=log_path)
        return JobResult(
            status="failed",
            exit_code=completed.returncode,
            log_path=log_path,
            error=f"job exited with code {completed.returncode}",
        )
    finally:
        workspaces.remove_worktree(job.repo, worktree)
