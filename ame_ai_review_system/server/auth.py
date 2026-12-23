"""GitHub App authentication: JWT signing and installation token cache."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, cast

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


class AuthError(RuntimeError):
    """Raised when GitHub App authentication fails."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def create_app_jwt(
    app_id: int,
    private_key_pem: str,
    *,
    now: float | None = None,
    ttl_seconds: int = 540,
) -> str:
    """Create a short-lived RS256 JWT for a GitHub App."""
    timestamp = int(time.time() if now is None else now)
    header = _b64url(
        json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode()
    )
    payload = _b64url(
        json.dumps(
            {"iat": timestamp - 60, "exp": timestamp + ttl_seconds, "iss": app_id},
            separators=(",", ":"),
        ).encode(),
    )
    signing_input = f"{header}.{payload}".encode()
    try:
        key = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"), password=None
        )
    except (ValueError, TypeError) as exc:
        msg = f"invalid GitHub App private key: {exc}"
        raise AuthError(msg) from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        msg = "GitHub App private key must be an RSA key"
        raise AuthError(msg)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64url(signature)}"


def _request_json(
    method: str,
    url: str,
    token: str,
    *,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", "ame-ai-review-system")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        msg = f"unsupported URL scheme for GitHub API request: {parsed.scheme!r}"
        raise AuthError(msg)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        msg = f"GitHub API {method} {url} failed: HTTP {exc.code}: {detail}"
        raise AuthError(msg) from exc
    except urllib.error.URLError as exc:
        msg = f"GitHub API {method} {url} failed: {exc}"
        raise AuthError(msg) from exc
    if not raw.strip():
        return {}
    return json.loads(raw)


class GitHubAppAuth:
    """Mints installation tokens for one GitHub App and caches them."""

    def __init__(
        self,
        app_id: int,
        private_key_pem: str,
        *,
        api_url: str = "https://api.github.com",
        refresh_margin_seconds: int = 300,
    ) -> None:
        """Create an authenticator for one GitHub App."""
        self.app_id = app_id
        self.private_key_pem = private_key_pem
        self.api_url = api_url.rstrip("/")
        self.refresh_margin_seconds = refresh_margin_seconds
        self._cache: dict[int, tuple[str, float]] = {}

    def app_info(self) -> dict[str, Any]:
        """Return GET /app (used by doctor to validate the credentials)."""
        jwt_token = create_app_jwt(self.app_id, self.private_key_pem)
        data = _request_json("GET", f"{self.api_url}/app", jwt_token)
        return cast("dict[str, Any]", data) if isinstance(data, dict) else {}

    def installation_token(
        self, installation_id: int, *, now: float | None = None
    ) -> str:
        """Return a cached or freshly minted installation access token."""
        timestamp = time.time() if now is None else now
        cached = self._cache.get(installation_id)
        if cached is not None:
            token, expires_at = cached
            if expires_at - timestamp > self.refresh_margin_seconds:
                return token
        jwt_token = create_app_jwt(self.app_id, self.private_key_pem, now=timestamp)
        data = _request_json(
            "POST",
            f"{self.api_url}/app/installations/{installation_id}/access_tokens",
            jwt_token,
        )
        if not isinstance(data, dict):
            msg = f"unexpected token response for installation {installation_id}"
            raise AuthError(msg)
        token_data = cast("dict[str, Any]", data)
        token = str(token_data.get("token", ""))
        expires_at_raw = str(token_data.get("expires_at", ""))
        if not token:
            msg = f"no token returned for installation {installation_id}"
            raise AuthError(msg)
        expires_at = timestamp + 3600.0
        if expires_at_raw:
            try:
                from datetime import datetime

                expires_at = datetime.fromisoformat(expires_at_raw).timestamp()
            except ValueError:
                expires_at = timestamp + 3600.0
        self._cache[installation_id] = (token, expires_at)
        return token
