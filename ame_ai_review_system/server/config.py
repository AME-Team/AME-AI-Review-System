"""Server configuration for the resident PR review daemon.

The server keeps every review setting on the server host: per-repository
overrides, prompts and secrets never live in target repositories.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

DEFAULT_CONFIG_PATH = "/etc/ame-ai-review/server.json"
DEFAULT_API_URL = "https://api.github.com"
DEFAULT_GIT_BASE_URL = "https://github.com"
MAX_TCP_PORT = 65535

# Keys that belong to the server itself and must not be forwarded to review_config.
_SERVER_ONLY_KEYS = frozenset(
    {
        "enabled",
        "auto_review",
        "prompts_dir",
        "prompt_file",
    },
)


def _empty_dict() -> dict[str, Any]:
    return {}


class ConfigError(RuntimeError):
    """Raised when the server configuration is missing or malformed."""


@dataclass(frozen=True)
class AppConfig:
    """One GitHub App = one reviewer identity."""

    app_id: int
    reviewer: str
    private_key_file: Path | None = None
    webhook_secret_file: Path | None = None
    private_key: str | None = None
    webhook_secret: str | None = None
    prompt_file: Path | None = None

    def read_webhook_secret(self) -> str:
        """Return the webhook secret from env, inline value or file."""
        env_value = os.environ.get(f"AME_WEBHOOK_SECRET_{self.app_id}", "").strip()
        if env_value:
            return env_value
        if self.webhook_secret is not None:
            return self.webhook_secret
        if self.webhook_secret_file is None:
            msg = (
                f"app {self.app_id} ({self.reviewer}) has no webhook secret configured"
            )
            raise ConfigError(msg)
        try:
            secret = self.webhook_secret_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            msg = f"cannot read webhook secret file {self.webhook_secret_file}: {exc}"
            raise ConfigError(msg) from exc
        if not secret:
            msg = f"webhook secret file {self.webhook_secret_file} is empty"
            raise ConfigError(msg)
        return secret

    def read_private_key(self) -> str:
        """Return the GitHub App private key PEM from env, inline value or file."""
        env_value = os.environ.get(f"AME_PRIVATE_KEY_{self.app_id}", "").strip()
        if env_value:
            return env_value.replace("\\n", "\n")
        if self.private_key is not None:
            return self.private_key
        if self.private_key_file is None:
            msg = f"app {self.app_id} ({self.reviewer}) has no private key configured"
            raise ConfigError(msg)
        try:
            pem = self.private_key_file.read_text(encoding="utf-8")
        except OSError as exc:
            msg = f"cannot read private key file {self.private_key_file}: {exc}"
            raise ConfigError(msg) from exc
        if not pem.strip():
            msg = f"private key file {self.private_key_file} is empty"
            raise ConfigError(msg)
        return pem


@dataclass(frozen=True)
class WorkersConfig:
    """Worker pool and job lifecycle settings."""

    max_jobs: int = 2
    job_timeout_sec: int = 1800
    poll_interval_sec: float = 1.0
    max_attempts: int = 2


@dataclass(frozen=True)
class ServerConfig:
    """Validated server configuration."""

    listen_host: str = "127.0.0.1"
    listen_port: int = 8790
    state_dir: Path = Path("/var/lib/ame-ai-review")
    orgs: tuple[str, ...] = ()
    apps: tuple[AppConfig, ...] = ()
    workers: WorkersConfig = field(default_factory=WorkersConfig)
    review: dict[str, Any] = field(default_factory=_empty_dict)
    repos: dict[str, dict[str, Any]] = field(default_factory=_empty_dict)
    prompts_dir: Path | None = None
    rate_limit: dict[str, Any] = field(default_factory=_empty_dict)
    api_url: str = DEFAULT_API_URL
    git_base_url: str = DEFAULT_GIT_BASE_URL
    config_path: Path | None = None

    def app_for_id(self, app_id: int | None) -> AppConfig | None:
        """Return the app matching a GitHub App id (webhook target id)."""
        if app_id is None:
            return self.apps[0] if len(self.apps) == 1 else None
        for app in self.apps:
            if app.app_id == app_id:
                return app
        return None

    def app_for_reviewer(self, reviewer: str) -> AppConfig | None:
        """Return the app that posts as the given reviewer."""
        for app in self.apps:
            if app.reviewer == reviewer:
                return app
        return None

    def is_repo_allowed(self, repo: str) -> bool:
        """Check the org allowlist (empty list allows every repository)."""
        if not self.orgs:
            return True
        owner = repo.split("/", 1)[0]
        return owner in self.orgs

    def repo_enabled(self, repo: str) -> bool:
        """Check whether a repository override disables the repository."""
        override = self.repos.get(repo, {})
        enabled = override.get("enabled", True)
        return bool(enabled)

    def auto_review_on_open(self) -> bool:
        """Whether PR creation triggers an automatic review."""
        auto = self.review.get("auto_review")
        if isinstance(auto, dict):
            return bool(cast("dict[str, Any]", auto).get("on_open", True))
        return True

    def skip_draft(self) -> bool:
        """Whether draft PRs are skipped at creation time."""
        auto = self.review.get("auto_review")
        if isinstance(auto, dict):
            return bool(cast("dict[str, Any]", auto).get("skip_draft", True))
        return True

    def rate_limit_enabled(self) -> bool:
        """Whether the built-in webhook rate limiter is active."""
        return bool(self.rate_limit.get("enabled", True))

    def rate_limit_rpm(self) -> int:
        """Return allowed webhook requests per minute per client IP."""
        return int(self.rate_limit.get("requests_per_minute", 60))

    def rate_limit_burst(self) -> int:
        """Return the burst capacity of the per-client token bucket."""
        return int(self.rate_limit.get("burst", 20))

    def allow_fork_prs(self) -> bool:
        """Whether fork pull requests are reviewed (default: no)."""
        auto = self.review.get("auto_review")
        if isinstance(auto, dict):
            return bool(cast("dict[str, Any]", auto).get("allow_fork_prs", False))
        return False

    def review_settings_for(self, repo: str) -> dict[str, Any]:
        """Merge server defaults with the per-repository override."""
        override = self.repos.get(repo, {})
        return {
            key: value
            for key, value in (*self.review.items(), *override.items())
            if key not in _SERVER_ONLY_KEYS
        }

    def prompt_file_for(self, app: AppConfig, repo: str) -> Path | None:
        """Resolve the reviewer prompt: repo override > app > prompts_dir."""
        override = self.repos.get(repo, {})
        repo_prompt = override.get("prompt_file")
        if isinstance(repo_prompt, str) and repo_prompt:
            return Path(repo_prompt).expanduser()
        if app.prompt_file is not None:
            return app.prompt_file
        if self.prompts_dir is not None:
            candidate = self.prompts_dir / f"{app.reviewer}.txt"
            if candidate.is_file():
                return candidate
        return None


def _require_mapping(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        msg = f"{where} must be a JSON object"
        raise ConfigError(msg)
    return cast("dict[str, Any]", value)


def _parse_listen(raw: object) -> tuple[str, int]:
    text = str(raw).strip()
    if not text:
        msg = "listen must not be empty"
        raise ConfigError(msg)
    host, sep, port_text = text.rpartition(":")
    if not sep:
        msg = f"listen must be host:port, got {text!r}"
        raise ConfigError(msg)
    try:
        port = int(port_text)
    except ValueError as exc:
        msg = f"listen port must be an integer, got {port_text!r}"
        raise ConfigError(msg) from exc
    if not 0 < port <= MAX_TCP_PORT:
        msg = f"listen port out of range: {port}"
        raise ConfigError(msg)
    return host or "127.0.0.1", port


def _resolve_path(raw: object, base_dir: Path) -> Path | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path


def _parse_app(raw: object, base_dir: Path, index: int) -> AppConfig:
    data = _require_mapping(raw, f"apps[{index}]")
    app_id_raw = data.get("app_id")
    if isinstance(app_id_raw, bool) or not isinstance(app_id_raw, int):
        msg = f"apps[{index}].app_id must be an integer"
        raise ConfigError(msg)
    reviewer = str(data.get("reviewer", "")).strip()
    if not reviewer:
        msg = f"apps[{index}].reviewer is required"
        raise ConfigError(msg)
    return AppConfig(
        app_id=app_id_raw,
        reviewer=reviewer,
        private_key_file=_resolve_path(data.get("private_key_file"), base_dir),
        webhook_secret_file=_resolve_path(data.get("webhook_secret_file"), base_dir),
        private_key=(
            str(data["private_key"]) if data.get("private_key") is not None else None
        ),
        webhook_secret=(
            str(data["webhook_secret"])
            if data.get("webhook_secret") is not None
            else None
        ),
        prompt_file=_resolve_path(data.get("prompt_file"), base_dir),
    )


def load_server_config(path: str | Path | None = None) -> ServerConfig:
    """Load and validate the server configuration JSON."""
    if path is None:
        env_path = os.environ.get("AME_SERVER_CONFIG", "").strip()
        path = env_path or DEFAULT_CONFIG_PATH
    config_path = Path(path).expanduser()
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"cannot read server config {config_path}: {exc}"
        raise ConfigError(msg) from exc
    try:
        data: object = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        msg = f"server config {config_path} is not valid JSON: {exc}"
        raise ConfigError(msg) from exc
    root = _require_mapping(data, "server config")
    base_dir = config_path.resolve().parent

    host, port = _parse_listen(root.get("listen", "127.0.0.1:8790"))

    state_dir = _resolve_path(root.get("state_dir", "/var/lib/ame-ai-review"), base_dir)
    if state_dir is None:
        msg = "state_dir must not be empty"
        raise ConfigError(msg)

    orgs_raw = root.get("orgs", [])
    if not isinstance(orgs_raw, list):
        msg = "orgs must be an array of strings"
        raise ConfigError(msg)
    orgs_list = cast("list[object]", orgs_raw)
    orgs = tuple(str(org) for org in orgs_list if str(org).strip())

    apps_raw = root.get("apps", [])
    if not isinstance(apps_raw, list) or not apps_raw:
        msg = "apps must be a non-empty array"
        raise ConfigError(msg)
    apps_list = cast("list[object]", apps_raw)
    apps = tuple(
        _parse_app(item, base_dir, index) for index, item in enumerate(apps_list)
    )
    app_ids = [app.app_id for app in apps]
    if len(set(app_ids)) != len(app_ids):
        msg = "apps[].app_id values must be unique"
        raise ConfigError(msg)
    reviewers = [app.reviewer for app in apps]
    if len(set(reviewers)) != len(reviewers):
        msg = "apps[].reviewer values must be unique"
        raise ConfigError(msg)

    workers_raw = root.get("workers", {})
    workers_data = _require_mapping(workers_raw, "workers")
    workers = WorkersConfig(
        max_jobs=int(workers_data.get("max_jobs", 2)),
        job_timeout_sec=int(workers_data.get("job_timeout_sec", 1800)),
        poll_interval_sec=float(workers_data.get("poll_interval_sec", 1.0)),
        max_attempts=int(workers_data.get("max_attempts", 2)),
    )
    if workers.max_jobs < 1:
        msg = "workers.max_jobs must be >= 1"
        raise ConfigError(msg)

    review = _require_mapping(root.get("review", {}), "review")
    rate_limit = _require_mapping(root.get("rate_limit", {}), "rate_limit")
    repos_raw = root.get("repos", {})
    repos_data = _require_mapping(repos_raw, "repos")
    repos: dict[str, dict[str, Any]] = {}
    for repo_name, override in repos_data.items():
        repos[str(repo_name)] = _require_mapping(override, f"repos[{repo_name}]")

    return ServerConfig(
        listen_host=host,
        listen_port=port,
        state_dir=state_dir,
        orgs=orgs,
        apps=apps,
        workers=workers,
        review=dict(review),
        rate_limit=dict(rate_limit),
        repos=repos,
        prompts_dir=_resolve_path(root.get("prompts_dir"), base_dir),
        api_url=str(root.get("api_url", DEFAULT_API_URL)).rstrip("/"),
        git_base_url=str(root.get("git_base_url", DEFAULT_GIT_BASE_URL)).rstrip("/"),
        config_path=config_path,
    )


def write_review_config(settings: dict[str, Any], path: Path) -> Path:
    """Materialise merged review settings as a JSON file for review_config."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return path
