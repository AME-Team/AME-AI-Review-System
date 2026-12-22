"""Tests for server CLI commands (doctor / status / serve)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ame_ai_review_system import main as cli_main
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")


def _write_config(tmp_path: Path) -> Path:
    path = tmp_path / "server.json"
    path.write_text(
        json.dumps({
            "listen": "127.0.0.1:8790",
            "state_dir": str(tmp_path / "state"),
            "orgs": ["AME-Team"],
            "apps": [
                {
                    "app_id": 7,
                    "reviewer": "ame-ai-reviewer",
                    "private_key": _pem(),
                    "webhook_secret": "secret",
                }
            ],
        }),
        encoding="utf-8",
    )
    return path


def test_doctor_passes_with_valid_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_config(tmp_path)
    assert cli_main.main(["doctor", "--config", str(path)]) == 0
    out = capsys.readouterr().out
    assert "all checks passed" in out
    assert "webhook secret set" in out


def test_doctor_fails_on_missing_config(tmp_path: Path) -> None:
    assert cli_main.main(["doctor", "--config", str(tmp_path / "missing.json")]) == 1


def test_doctor_fails_when_secret_missing(tmp_path: Path) -> None:
    path = tmp_path / "server.json"
    path.write_text(
        json.dumps({
            "state_dir": str(tmp_path / "state"),
            "apps": [
                {"app_id": 7, "reviewer": "ame-ai-reviewer", "private_key": _pem()}
            ],
        }),
        encoding="utf-8",
    )
    assert cli_main.main(["doctor", "--config", str(path)]) == 1


def test_status_reports_empty_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_config(tmp_path)
    assert cli_main.main(["status", "--config", str(path)]) == 0
    data: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert data["stats"]["queued"] == 0
    assert data["jobs"] == []


def test_serve_fails_on_missing_config(tmp_path: Path) -> None:
    assert cli_main.main(["serve", "--config", str(tmp_path / "missing.json")]) == 1
