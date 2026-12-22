"""HTTP-level tests for the webhook receiver."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ame_ai_review_system.server import service
from ame_ai_review_system.server.config import AppConfig, ServerConfig
from ame_ai_review_system.server.store import Store
from ame_ai_review_system.server.workspaces import WorkspaceManager

SECRET = "topsecret"


def _post(
    port: int,
    payload: dict[str, Any],
    *,
    event: str = "pull_request",
    delivery: str = "delivery-1",
    secret: str = SECRET,
    app_id: int | None = 7,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/webhooks/github", data=body, method="POST"
    )
    request.add_header("Content-Type", "application/json")
    request.add_header("X-GitHub-Event", event)
    request.add_header("X-GitHub-Delivery", delivery)
    request.add_header("X-Hub-Signature-256", sig)
    if app_id is not None:
        request.add_header("X-GitHub-Hook-Installation-Target-ID", str(app_id))
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _payload(action: str = "opened", *, draft: bool = False) -> dict[str, Any]:
    return {
        "action": action,
        "repository": {"full_name": "AME-Team/demo", "archived": False},
        "installation": {"id": 555},
        "pull_request": {
            "number": 12,
            "draft": draft,
            "head": {"sha": "a" * 40, "repo": {"full_name": "AME-Team/demo"}},
            "base": {"ref": "main"},
        },
    }


def test_webhook_endpoint_accepts_and_dedupes(tmp_path: Path) -> None:
    config = ServerConfig(
        state_dir=tmp_path,
        orgs=("AME-Team",),
        apps=(AppConfig(app_id=7, reviewer="ame-ai-reviewer", webhook_secret=SECRET),),
    )
    store = Store(tmp_path / "state.db")
    httpd = service.ReviewHTTPServer(
        ("127.0.0.1", 0),
        config=config,
        store=store,
        authenticators={},
        workspaces=WorkspaceManager(tmp_path),
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = int(httpd.server_address[1])
    try:
        status, body = _post(port, _payload())
        assert status == 202
        assert len(body["queued"]) == 1

        status, body = _post(port, _payload(), delivery="delivery-1")
        assert status == 200
        assert body["status"] == "duplicate"

        status, body = _post(port, _payload(draft=True), delivery="delivery-2")
        assert status == 202
        assert body["queued"] == []

        status, body = _post(port, _payload(), delivery="delivery-3", secret="wrong")
        assert status == 401

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/healthz", timeout=5
        ) as response:
            health = json.loads(response.read().decode())
        assert health == {"status": "ok", "queued": 1, "running": 0}

        status, body = _post(port, _payload(action="closed"), delivery="delivery-4")
        assert status == 202
        assert store.stats()["queued"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_rate_limiter_token_bucket() -> None:
    limiter = service.RateLimiter(60, burst=2)
    assert limiter.allow("1.2.3.4", now=100.0)
    assert limiter.allow("1.2.3.4", now=100.0)
    assert not limiter.allow("1.2.3.4", now=100.0)
    assert limiter.allow("5.6.7.8", now=100.0)
    # 1 token refills after 1 second at 60/min.
    assert limiter.allow("1.2.3.4", now=101.0)


def test_webhook_rate_limit_returns_429(tmp_path: Path) -> None:
    config = ServerConfig(
        state_dir=tmp_path,
        orgs=("AME-Team",),
        apps=(AppConfig(app_id=7, reviewer="ame-ai-reviewer", webhook_secret=SECRET),),
        rate_limit={"requests_per_minute": 1, "burst": 1},
    )
    store = Store(tmp_path / "state.db")
    httpd = service.ReviewHTTPServer(
        ("127.0.0.1", 0),
        config=config,
        store=store,
        authenticators={},
        workspaces=WorkspaceManager(tmp_path),
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = int(httpd.server_address[1])
    try:
        status, _body = _post(port, _payload(), delivery="rl-1")
        assert status == 202
        status, body = _post(port, _payload(), delivery="rl-2")
        assert status == 429
        assert body["error"] == "rate limit exceeded"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
