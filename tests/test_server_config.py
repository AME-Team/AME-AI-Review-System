"""Tests for the server configuration loader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ame_ai_review_system.server import config as server_config


def _write_config(tmp_path: Path, data: dict[str, object]) -> Path:
    path = tmp_path / "server.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _base_data(tmp_path: Path) -> dict[str, object]:
    return {
        "listen": "127.0.0.1:8790",
        "state_dir": str(tmp_path / "state"),
        "orgs": ["AME-Team"],
        "apps": [
            {
                "app_id": 111,
                "reviewer": "ame-ai-reviewer",
                "private_key": "KEY",
                "webhook_secret": "SECRET",
            }
        ],
        "review": {
            "engine": "claude",
            "pr_max_reviews": 3,
            "auto_review": {"on_open": True, "skip_draft": True},
        },
        "repos": {
            "AME-Team/demo": {"engine": "opencode", "pr_max_reviews": 5},
        },
    }


def test_load_server_config_basic(tmp_path: Path) -> None:
    path = _write_config(tmp_path, _base_data(tmp_path))
    cfg = server_config.load_server_config(path)
    assert (cfg.listen_host, cfg.listen_port) == ("127.0.0.1", 8790)
    assert cfg.state_dir == tmp_path / "state"
    assert cfg.orgs == ("AME-Team",)
    assert cfg.apps[0].app_id == 111
    assert cfg.apps[0].read_webhook_secret() == "SECRET"
    assert cfg.apps[0].read_private_key() == "KEY"
    assert cfg.is_repo_allowed("AME-Team/demo")
    assert not cfg.is_repo_allowed("other/demo")
    assert cfg.auto_review_on_open()
    assert cfg.skip_draft()


def test_review_settings_merge_excludes_server_keys(tmp_path: Path) -> None:
    cfg = server_config.load_server_config(
        _write_config(tmp_path, _base_data(tmp_path))
    )
    default = cfg.review_settings_for("AME-Team/other")
    assert default == {"engine": "claude", "pr_max_reviews": 3}
    override = cfg.review_settings_for("AME-Team/demo")
    assert override == {"engine": "opencode", "pr_max_reviews": 5}


def test_repo_can_be_disabled(tmp_path: Path) -> None:
    data = _base_data(tmp_path)
    data["repos"] = {"AME-Team/demo": {"enabled": False}}
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    assert not cfg.repo_enabled("AME-Team/demo")
    assert cfg.repo_enabled("AME-Team/other")


def test_rate_limit_defaults_and_override(tmp_path: Path) -> None:
    cfg = server_config.load_server_config(
        _write_config(tmp_path, _base_data(tmp_path))
    )
    assert cfg.rate_limit_enabled()
    assert cfg.rate_limit_rpm() == 60
    assert cfg.rate_limit_burst() == 20
    data = _base_data(tmp_path)
    data["rate_limit"] = {"enabled": False, "requests_per_minute": 10, "burst": 5}
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    assert not cfg.rate_limit_enabled()
    assert cfg.rate_limit_rpm() == 10
    assert cfg.rate_limit_burst() == 5


def test_allow_fork_prs_defaults_false(tmp_path: Path) -> None:
    cfg = server_config.load_server_config(
        _write_config(tmp_path, _base_data(tmp_path))
    )
    assert not cfg.allow_fork_prs()
    data = _base_data(tmp_path)
    data["review"] = {"auto_review": {"allow_fork_prs": True}}
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    assert cfg.allow_fork_prs()


def test_auto_review_can_be_disabled(tmp_path: Path) -> None:
    data = _base_data(tmp_path)
    data["review"] = {"auto_review": {"on_open": False, "skip_draft": False}}
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    assert not cfg.auto_review_on_open()
    assert not cfg.skip_draft()


def test_prompt_file_precedence(tmp_path: Path) -> None:
    data = _base_data(tmp_path)
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "ame-ai-reviewer.txt").write_text("default", encoding="utf-8")
    repo_prompt = tmp_path / "repo-prompt.txt"
    repo_prompt.write_text("repo", encoding="utf-8")
    app_prompt = tmp_path / "app-prompt.txt"
    app_prompt.write_text("app", encoding="utf-8")
    data["prompts_dir"] = str(prompts)
    data["repos"] = {"AME-Team/demo": {"prompt_file": str(repo_prompt)}}
    data["apps"] = [
        {
            "app_id": 111,
            "reviewer": "ame-ai-reviewer",
            "private_key": "KEY",
            "webhook_secret": "SECRET",
            "prompt_file": str(app_prompt),
        }
    ]
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    app = cfg.apps[0]
    assert cfg.prompt_file_for(app, "AME-Team/demo") == repo_prompt
    assert cfg.prompt_file_for(app, "AME-Team/other") == app_prompt
    app_no_prompt = server_config.AppConfig(app_id=1, reviewer="ame-ai-reviewer")
    assert (
        cfg.prompt_file_for(app_no_prompt, "AME-Team/other")
        == prompts / "ame-ai-reviewer.txt"
    )


def test_secret_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _base_data(tmp_path)
    data["apps"] = [{"app_id": 111, "reviewer": "ame-ai-reviewer"}]
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    app = cfg.apps[0]
    monkeypatch.setenv("AME_WEBHOOK_SECRET_111", "ENVSECRET")
    monkeypatch.setenv("AME_PRIVATE_KEY_111", "LINE1\\nLINE2")
    assert app.read_webhook_secret() == "ENVSECRET"
    assert app.read_private_key() == "LINE1\nLINE2"


def test_missing_secret_raises(tmp_path: Path) -> None:
    data = _base_data(tmp_path)
    data["apps"] = [{"app_id": 111, "reviewer": "ame-ai-reviewer"}]
    cfg = server_config.load_server_config(_write_config(tmp_path, data))
    with pytest.raises(server_config.ConfigError):
        cfg.apps[0].read_webhook_secret()
    with pytest.raises(server_config.ConfigError):
        cfg.apps[0].read_private_key()


def _expect_invalid(tmp_path: Path, data: dict[str, object], message: str) -> None:
    path = _write_config(tmp_path, data)
    with pytest.raises(server_config.ConfigError, match=message):
        server_config.load_server_config(path)


def test_invalid_config_raises(tmp_path: Path) -> None:
    data = _base_data(tmp_path)
    data["apps"] = []
    _expect_invalid(tmp_path, data, "apps")

    data = _base_data(tmp_path)
    data["listen"] = "bad"
    _expect_invalid(tmp_path, data, "listen")

    data = _base_data(tmp_path)
    data["listen"] = "host:99999"
    _expect_invalid(tmp_path, data, "listen")

    data = _base_data(tmp_path)
    data["orgs"] = "AME-Team"
    _expect_invalid(tmp_path, data, "orgs")

    data = _base_data(tmp_path)
    data["apps"] = [
        {"app_id": 111, "reviewer": "ame-ai-reviewer"},
        {"app_id": 111, "reviewer": "other"},
    ]
    _expect_invalid(tmp_path, data, "unique")


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(server_config.ConfigError):
        server_config.load_server_config(tmp_path / "missing.json")


def test_write_review_config(tmp_path: Path) -> None:
    out = server_config.write_review_config(
        {"engine": "claude"}, tmp_path / "sub" / "cfg.json"
    )
    assert json.loads(out.read_text(encoding="utf-8")) == {"engine": "claude"}
