"""HTTP webhook receiver and worker pool for the resident server."""

from __future__ import annotations

import json
import logging
import os
import signal
import sqlite3
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

from typing_extensions import override

from ame_ai_review_system.server import webhook
from ame_ai_review_system.server.auth import AuthError, GitHubAppAuth
from ame_ai_review_system.server.config import ConfigError, ServerConfig
from ame_ai_review_system.server.store import Store
from ame_ai_review_system.server.worker import execute_job
from ame_ai_review_system.server.workspaces import WorkspaceError, WorkspaceManager

MAX_WEBHOOK_BYTES = 25 * 1024 * 1024
LEASE_GRACE_SECONDS = 600.0
SHUTDOWN_GRACE_SECONDS = 10.0

logger = logging.getLogger("ame_ai_review_system.server")


class RateLimiter:
    """In-memory per-client token bucket for the webhook endpoint."""

    def __init__(
        self, requests_per_minute: int, burst: int, max_clients: int = 10000
    ) -> None:
        """Configure refill rate (requests/minute) and burst capacity."""
        self.rate = max(requests_per_minute, 1) / 60.0
        self.capacity = max(burst, 1)
        self.max_clients = max_clients
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str, *, now: float | None = None) -> bool:
        """Consume one token for key; return False when the limit is exceeded."""
        timestamp = time.monotonic() if now is None else now
        with self._lock:
            if len(self._buckets) > self.max_clients:
                self._buckets.clear()
            tokens, last = self._buckets.get(key, (float(self.capacity), timestamp))
            tokens = min(float(self.capacity), tokens + (timestamp - last) * self.rate)
            if tokens < 1.0:
                self._buckets[key] = (tokens, timestamp)
                return False
            self._buckets[key] = (tokens - 1.0, timestamp)
            return True


class ReviewHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying shared server state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        config: ServerConfig,
        store: Store,
        authenticators: dict[int, GitHubAppAuth],
        workspaces: WorkspaceManager,
    ) -> None:
        """Bind the HTTP server with shared config, store, auth and workspaces."""
        self.config = config
        self.store = store
        self.authenticators = authenticators
        self.workspaces = workspaces
        self.rate_limiter = (
            RateLimiter(config.rate_limit_rpm(), config.rate_limit_burst())
            if config.rate_limit_enabled()
            else None
        )
        super().__init__(server_address, WebhookHandler)


class WebhookHandler(BaseHTTPRequestHandler):
    """Serves /webhooks/github and /healthz."""

    def _srv(self) -> ReviewHTTPServer:
        return cast("ReviewHTTPServer", self.server)

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Route HTTP access logs through the module logger."""
        logger.info("%s - %s", self.address_string(), format % args)

    def _send_json(
        self,
        status: int,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        """Serve /healthz and /readyz."""
        if self.path.split("?", 1)[0] in {"/healthz", "/readyz"}:
            stats = self._srv().store.stats()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "queued": stats["queued"],
                    "running": len(stats["running"]),
                },
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        """Accept GitHub webhook deliveries."""
        path = self.path.split("?", 1)[0]
        if path != "/webhooks/github":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        limiter = self._srv().rate_limiter
        if limiter is not None:
            client_ip = self.headers.get("CF-Connecting-IP") or self.client_address[0]
            if not limiter.allow(client_ip):
                logger.warning("rate limit exceeded for %s", client_ip)
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"error": "rate limit exceeded"},
                    extra_headers={"Retry-After": "60"},
                )
                return
        try:
            self._handle_webhook()
        except (ConfigError, AuthError, ValueError, TypeError) as exc:
            logger.warning("webhook rejected: %s", exc)
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (RuntimeError, OSError) as exc:
            logger.exception("webhook handler failed")
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def _handle_webhook(self) -> None:
        content_length_raw = self.headers.get("Content-Length", "0")
        try:
            content_length = int(content_length_raw)
        except ValueError:
            content_length = 0
        if content_length <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "empty body"})
            return
        if content_length > MAX_WEBHOOK_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "payload too large"}
            )
            return
        body = self.rfile.read(content_length)

        event = self.headers.get("X-GitHub-Event", "")
        delivery_id = self.headers.get("X-GitHub-Delivery", "")
        signature = self.headers.get("X-Hub-Signature-256")
        target_id_raw = self.headers.get("X-GitHub-Hook-Installation-Target-ID", "")
        app_id: int | None = None
        if target_id_raw.isdigit():
            app_id = int(target_id_raw)
        app = self._srv().config.app_for_id(app_id)
        if app is None:
            logger.warning("webhook for unknown app id %r", target_id_raw)
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown app"})
            return

        secret = app.read_webhook_secret()
        if not webhook.verify_signature(secret, body, signature):
            logger.warning("invalid webhook signature (app=%s)", app.app_id)
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid signature"})
            return

        try:
            payload_obj: object = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            msg = f"invalid JSON payload: {exc}"
            raise ValueError(msg) from exc
        if not isinstance(payload_obj, dict):
            msg = "payload must be a JSON object"
            raise TypeError(msg)
        payload = cast("dict[str, Any]", payload_obj)

        if not self._srv().store.record_delivery(delivery_id, event):
            logger.info("duplicate delivery %s ignored", delivery_id)
            self._send_json(HTTPStatus.OK, {"status": "duplicate"})
            return

        outcome = webhook.parse_event(
            event,
            payload,
            app=app,
            config=self._srv().config,
            delivery_id=delivery_id,
        )
        for repo, pr_number in outcome.cancel_prs:
            cancelled = self._srv().store.cancel_for_pr(repo, pr_number)
            logger.info(
                "cancelled %d queued job(s) for %s#%s", cancelled, repo, pr_number
            )

        queued: list[int] = []
        duplicates = 0
        for job in outcome.jobs:
            job_id = self._srv().store.enqueue(
                repo=job.repo,
                pr_number=job.pr_number,
                kind=job.kind,
                reviewer=job.reviewer,
                installation_id=job.installation_id,
                head_sha=job.head_sha,
                base_ref=job.base_ref,
                comment_id=job.comment_id,
                delivery_id=job.delivery_id,
                dedupe_key=job.dedupe_key,
                payload=job.payload,
                max_attempts=self._srv().config.workers.max_attempts,
            )
            if job_id is None:
                duplicates += 1
            else:
                queued.append(job_id)
        logger.info(
            "event=%s delivery=%s queued=%s duplicates=%d ignored=%s",
            event,
            delivery_id,
            queued,
            duplicates,
            outcome.ignored_reason,
        )
        self._send_json(
            HTTPStatus.ACCEPTED,
            {
                "status": "accepted",
                "queued": queued,
                "duplicates": duplicates,
                "ignored": outcome.ignored_reason,
            },
        )


def _dispatcher_loop(
    index: int,
    httpd: ReviewHTTPServer,
    stop_event: threading.Event,
) -> None:
    worker_id = f"worker-{index}-{os.getpid()}"
    config = httpd.config
    lease_seconds = float(config.workers.job_timeout_sec) + LEASE_GRACE_SECONDS
    while not stop_event.is_set():
        try:
            httpd.store.recover_expired_leases()
            job = httpd.store.claim_next(worker_id, lease_seconds=lease_seconds)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("failed to claim next job: %s", exc)
            stop_event.wait(config.workers.poll_interval_sec)
            continue
        if job is None:
            stop_event.wait(config.workers.poll_interval_sec)
            continue
        app = config.app_for_reviewer(job.reviewer)
        if app is None:
            httpd.store.finish(
                job.id, "failed", error=f"unknown reviewer {job.reviewer}"
            )
            continue
        auth = httpd.authenticators.get(app.app_id)
        if auth is None:
            httpd.store.finish(job.id, "failed", error=f"no auth for app {app.app_id}")
            continue
        logger.info(
            "job %d started: %s %s#%s reviewer=%s attempt=%d",
            job.id,
            job.kind,
            job.repo,
            job.pr_number,
            job.reviewer,
            job.attempts,
        )
        try:
            result = execute_job(
                job,
                config=config,
                app=app,
                auth=auth,
                store=httpd.store,
                workspaces=httpd.workspaces,
            )
        except (
            AuthError,
            ConfigError,
            WorkspaceError,
            RuntimeError,
            OSError,
            ValueError,
        ) as exc:
            logger.exception("job %d crashed", job.id)
            if job.attempts < job.max_attempts:
                httpd.store.requeue(job.id, error=str(exc))
            else:
                httpd.store.finish(job.id, "failed", error=str(exc))
            continue
        if result.status == "failed" and job.attempts < job.max_attempts:
            httpd.store.requeue(job.id, error=result.error)
            logger.warning(
                "job %d failed (exit %d), requeued: %s",
                job.id,
                result.exit_code,
                result.error,
            )
            continue
        httpd.store.finish(
            job.id,
            result.status,
            error=result.error,
            log_path=str(result.log_path) if result.log_path is not None else None,
        )
        logger.info(
            "job %d finished: status=%s exit=%d",
            job.id,
            result.status,
            result.exit_code,
        )


def serve(config: ServerConfig) -> int:
    """Run the webhook server and worker pool until SIGTERM/SIGINT."""
    logging.basicConfig(
        level=os.environ.get("AME_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    store = Store(config.state_dir / "state.db")
    recovered = store.recover_expired_leases()
    if recovered:
        logger.info("recovered %d expired job lease(s)", recovered)
    store.purge_deliveries()

    workspaces = WorkspaceManager(config.state_dir, git_base_url=config.git_base_url)
    authenticators: dict[int, GitHubAppAuth] = {}
    for app in config.apps:
        authenticators[app.app_id] = GitHubAppAuth(
            app.app_id,
            app.read_private_key(),
            api_url=config.api_url,
        )

    httpd = ReviewHTTPServer(
        (config.listen_host, config.listen_port),
        config=config,
        store=store,
        authenticators=authenticators,
        workspaces=workspaces,
    )
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        logger.info("received signal %d, shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    dispatchers = [
        threading.Thread(
            target=_dispatcher_loop,
            args=(index, httpd, stop_event),
            name=f"ame-worker-{index}",
            daemon=True,
        )
        for index in range(config.workers.max_jobs)
    ]
    for thread in dispatchers:
        thread.start()
    http_thread = threading.Thread(
        target=httpd.serve_forever,
        name="ame-webhook-http",
        daemon=True,
    )
    http_thread.start()
    logger.info(
        "listening on http://%s:%d (apps=%s, max_jobs=%d, state_dir=%s)",
        config.listen_host,
        config.listen_port,
        ",".join(f"{app.reviewer}:{app.app_id}" for app in config.apps),
        config.workers.max_jobs,
        config.state_dir,
    )
    try:
        while not stop_event.wait(1.0):
            pass
    finally:
        httpd.shutdown()
        httpd.server_close()
        http_thread.join(timeout=5.0)
        for thread in dispatchers:
            thread.join(timeout=SHUTDOWN_GRACE_SECONDS)
    return 0
