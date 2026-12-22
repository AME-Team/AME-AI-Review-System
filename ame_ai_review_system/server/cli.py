"""CLI subcommands for the resident review server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any, cast

from ame_ai_review_system.server.auth import AuthError, GitHubAppAuth, create_app_jwt
from ame_ai_review_system.server.config import ConfigError, load_server_config
from ame_ai_review_system.server.migrate import MigrateError, Migrator
from ame_ai_review_system.server.service import serve
from ame_ai_review_system.server.store import Store

if TYPE_CHECKING:
    from pathlib import Path


def cmd_serve(args: Any) -> int:
    """Run the resident server in the foreground (systemd ExecStart)."""
    try:
        config = load_server_config(args.config)
    except ConfigError as exc:
        print(f"[serve] {exc}", file=sys.stderr)
        return 1
    return serve(config)


def _check_state_dir(path: Path) -> list[str]:
    problems: list[str] = []
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".doctor-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print(f"  OK  state_dir writable: {path}")
    except OSError as exc:
        problems.append(f"state_dir not writable: {path}: {exc}")
        print(f"  NG  state_dir: {exc}")
    return problems


def cmd_doctor(args: Any) -> int:
    """Validate configuration, secrets, state directory and git."""
    try:
        config = load_server_config(args.config)
    except ConfigError as exc:
        print(f"[doctor] NG config: {exc}", file=sys.stderr)
        return 1
    print(f"[doctor] config: {config.config_path}")
    print(f"  OK  listen: {config.listen_host}:{config.listen_port}")
    print(f"  OK  orgs: {', '.join(config.orgs) or '(any)'}")
    problems = _check_state_dir(config.state_dir)

    try:
        git_version = subprocess.run(
            ["git", "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
        print(f"  OK  {git_version}")
    except (OSError, subprocess.SubprocessError) as exc:
        problems.append(f"git not available: {exc}")
        print(f"  NG  git: {exc}")

    for app in config.apps:
        try:
            secret = app.read_webhook_secret()
            print(
                f"  OK  app {app.reviewer} ({app.app_id}): webhook secret set ({len(secret)} chars)"
            )
        except ConfigError as exc:
            problems.append(str(exc))
            print(f"  NG  app {app.reviewer} webhook secret: {exc}")
        try:
            pem = app.read_private_key()
            create_app_jwt(app.app_id, pem)
            print(f"  OK  app {app.reviewer} ({app.app_id}): private key signs JWT")
        except (ConfigError, AuthError) as exc:
            problems.append(str(exc))
            print(f"  NG  app {app.reviewer} private key: {exc}")
            continue
        if args.online:
            try:
                info = GitHubAppAuth(app.app_id, pem, api_url=config.api_url).app_info()
                print(
                    f"  OK  app {app.reviewer} online: slug={info.get('slug')} "
                    f"id={info.get('id')}"
                )
            except AuthError as exc:
                problems.append(str(exc))
                print(f"  NG  app {app.reviewer} online check: {exc}")

    settings = config.review_settings_for("")
    print(
        f"  OK  review engine: {settings.get('engine', 'claude')} (settings keys={len(settings)})"
    )
    if problems:
        print(f"[doctor] {len(problems)} problem(s) found", file=sys.stderr)
        return 1
    print("[doctor] all checks passed")
    return 0


def cmd_status(args: Any) -> int:
    """Print queue statistics and recent jobs from the SQLite store."""
    try:
        config = load_server_config(args.config)
    except ConfigError as exc:
        print(f"[status] {exc}", file=sys.stderr)
        return 1
    store = Store(config.state_dir / "state.db")
    stats = store.stats()
    jobs = [
        {
            "id": job.id,
            "repo": job.repo,
            "pr": job.pr_number,
            "kind": job.kind,
            "reviewer": job.reviewer,
            "status": job.status,
            "attempts": job.attempts,
            "head_sha": job.head_sha[:12],
            "error": job.error,
            "log_path": job.log_path,
        }
        for job in store.list_jobs(limit=int(args.limit))
    ]
    print(json.dumps({"stats": stats, "jobs": jobs}, indent=2, ensure_ascii=False))
    return 0


def _migrate_token(args: Any) -> str:
    token = str(getattr(args, "token", "") or "").strip()
    if token:
        return token
    for key in ("GITHUB_PAT_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return ""


def cmd_migrate(args: Any) -> int:
    """Remove v0.x resources from repositories and open cleanup PRs."""
    token = _migrate_token(args)
    if not token:
        print(
            "[migrate] ERROR: token required (--token or GITHUB_PAT_TOKEN)",
            file=sys.stderr,
        )
        return 1
    api_url = args.api_url or os.environ.get("GITHUB_API_URL", "https://api.github.com")
    git_base = (
        "https://github.com"
        if api_url.rstrip("/") == "https://api.github.com"
        else api_url.rstrip("/")
    )
    migrator = Migrator(token, api_url=api_url, git_base_url=git_base)

    targets: list[tuple[str, str]] = []
    try:
        if args.org:
            targets.extend(
                (str(repo["full_name"]), str(repo.get("default_branch", "main")))
                for repo in migrator.list_org_repos(args.org)
            )
        repo_args = cast("list[str]", args.repo or [])
        targets.extend((name, args.default_branch) for name in repo_args)
    except MigrateError as exc:
        print(f"[migrate] ERROR: {exc}", file=sys.stderr)
        return 1
    if not targets:
        print("[migrate] no repositories to inspect", file=sys.stderr)
        return 1

    reports: list[dict[str, Any]] = []
    failed = 0
    for repo_name, default_branch in targets:
        try:
            report = migrator.process_repo(
                repo_name,
                default_branch=default_branch,
                dry_run=bool(args.dry_run),
            )
        except MigrateError as exc:
            failed += 1
            reports.append({"repo": repo_name, "status": "error", "error": str(exc)})
            print(f"[migrate] ERROR {repo_name}: {exc}", file=sys.stderr)
            continue
        reports.append(report)
        managed_list = cast("list[str]", report.get("managed", []))
        summary = ", ".join(managed_list) or "-"
        print(
            f"[migrate] {report['status']:14s} {repo_name} "
            f"(managed: {summary}; precommit: {report.get('prune_precommit')})"
        )
        if report.get("pr_url"):
            print(f"          PR: {report['pr_url']}")
    print(
        json.dumps(
            {"dry_run": bool(args.dry_run), "reports": reports},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 1 if failed else 0
