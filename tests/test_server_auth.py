"""Tests for GitHub App JWT signing and installation token caching."""

from __future__ import annotations

import base64
import json
from typing import Any, cast

import pytest
from ame_ai_review_system.server import auth
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def _keypair() -> tuple[str, rsa.RSAPublicKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    public = key.public_key()
    assert isinstance(public, rsa.RSAPublicKey)
    return pem, public


def _decode_part(part: str) -> dict[str, Any]:
    padded = part + "=" * (-len(part) % 4)
    data: object = json.loads(base64.urlsafe_b64decode(padded))
    assert isinstance(data, dict)
    return cast("dict[str, Any]", data)


def test_create_app_jwt_signature_and_claims() -> None:
    pem, public = _keypair()
    token = auth.create_app_jwt(1234, pem, now=1000.0)
    header_b64, payload_b64, sig_b64 = token.split(".")
    header = _decode_part(header_b64)
    payload = _decode_part(payload_b64)
    assert header == {"alg": "RS256", "typ": "JWT"}
    assert payload["iss"] == 1234
    assert payload["iat"] == 940
    assert payload["exp"] == 1540
    sig = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
    public.verify(
        sig,
        f"{header_b64}.{payload_b64}".encode(),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_create_app_jwt_rejects_bad_key() -> None:
    with pytest.raises(auth.AuthError):
        auth.create_app_jwt(1, "not a pem")


def test_installation_token_is_cached_and_refreshed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pem, _ = _keypair()
    calls: list[str] = []

    def fake_request(method: str, url: str, token: str, **kwargs: Any) -> Any:
        calls.append(url)
        return {"token": f"tok-{len(calls)}", "expires_at": "1970-01-01T02:00:00Z"}

    monkeypatch.setattr(auth, "_request_json", fake_request)
    app = auth.GitHubAppAuth(1, pem, api_url="https://api.github.com")
    first = app.installation_token(555, now=1000.0)
    assert first == "tok-1"
    assert app.installation_token(555, now=1100.0) == "tok-1"
    assert len(calls) == 1
    # Expiry at 7200 -> inside the 300s refresh margin at 7000.
    second = app.installation_token(555, now=7000.0)
    assert second == "tok-2"
    assert len(calls) == 2


def test_installation_token_missing_token_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pem, _ = _keypair()

    def fake_request(*_a: object, **_k: object) -> dict[str, str]:
        return {"expires_at": "x"}

    monkeypatch.setattr(auth, "_request_json", fake_request)
    app = auth.GitHubAppAuth(1, pem)
    with pytest.raises(auth.AuthError):
        app.installation_token(555, now=1000.0)
