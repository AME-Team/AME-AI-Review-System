"""SQLite-backed delivery dedupe and job queue.

GitHub remains the source of truth for durable review history (the
``reviewed-sha`` markers in review bodies); this store only holds transient
queue state, leases and delivery dedupe records.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id TEXT PRIMARY KEY,
    event TEXT NOT NULL,
    received_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL DEFAULT '',
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('review', 'reply')),
    reviewer TEXT NOT NULL,
    installation_id INTEGER NOT NULL,
    head_sha TEXT NOT NULL DEFAULT '',
    base_ref TEXT NOT NULL DEFAULT 'main',
    comment_id INTEGER,
    dedupe_key TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed', 'skipped', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    worker_id TEXT,
    lease_expires_at REAL,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    error TEXT,
    log_path TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status, id);
CREATE INDEX IF NOT EXISTS idx_jobs_pr ON jobs (repo, pr_number, kind, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active_dedupe
    ON jobs (dedupe_key) WHERE status IN ('queued', 'running');
"""

_ACTIVE_STATUSES = ("queued", "running")


class StoreError(RuntimeError):
    """Raised for store misuse or unexpected database state."""


@dataclass(frozen=True)
class Job:
    """A row of the jobs table."""

    id: int
    delivery_id: str
    repo: str
    pr_number: int
    kind: str
    reviewer: str
    installation_id: int
    head_sha: str
    base_ref: str
    comment_id: int | None
    payload: dict[str, Any]
    status: str
    attempts: int
    max_attempts: int
    error: str | None
    created_at: float
    log_path: str | None


def _row_to_job(row: sqlite3.Row) -> Job:
    payload_raw = row["payload_json"]
    try:
        payload: dict[str, Any] = json.loads(payload_raw) if payload_raw else {}
    except json.JSONDecodeError:
        payload = {}
    return Job(
        id=int(row["id"]),
        delivery_id=str(row["delivery_id"]),
        repo=str(row["repo"]),
        pr_number=int(row["pr_number"]),
        kind=str(row["kind"]),
        reviewer=str(row["reviewer"]),
        installation_id=int(row["installation_id"]),
        head_sha=str(row["head_sha"]),
        base_ref=str(row["base_ref"]),
        comment_id=(int(row["comment_id"]) if row["comment_id"] is not None else None),
        payload=payload,
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        error=str(row["error"]) if row["error"] is not None else None,
        created_at=float(row["created_at"]),
        log_path=str(row["log_path"]) if row["log_path"] is not None else None,
    )


class Store:
    """SQLite store with one short-lived connection per operation."""

    def __init__(self, db_path: Path) -> None:
        """Open (or create) the SQLite store at db_path."""
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def record_delivery(
        self, delivery_id: str, event: str, *, now: float | None = None
    ) -> bool:
        """Record a delivery id; return False when it was already seen."""
        if not delivery_id:
            return True
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO deliveries (delivery_id, event, received_at) VALUES (?, ?, ?)",
                    (delivery_id, event, timestamp),
                )
            except sqlite3.IntegrityError:
                return False
        return True

    def enqueue(
        self,
        *,
        repo: str,
        pr_number: int,
        kind: str,
        reviewer: str,
        installation_id: int,
        head_sha: str = "",
        base_ref: str = "main",
        comment_id: int | None = None,
        delivery_id: str = "",
        dedupe_key: str,
        payload: dict[str, Any] | None = None,
        max_attempts: int = 2,
        now: float | None = None,
    ) -> int | None:
        """Enqueue a job; return None when an equivalent job is still active."""
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM jobs WHERE dedupe_key = ? AND status IN ('queued', 'running')",
                (dedupe_key,),
            ).fetchone()
            if existing is not None:
                conn.rollback()
                return None
            # Only one pending job per PR/reviewer/kind; newer requests supersede queued ones.
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ?, error = ? "
                "WHERE repo = ? AND pr_number = ? AND kind = ? AND reviewer = ? "
                "AND status = 'queued'",
                (
                    timestamp,
                    "superseded by newer request",
                    repo,
                    pr_number,
                    kind,
                    reviewer,
                ),
            )
            cursor = conn.execute(
                "INSERT INTO jobs (delivery_id, repo, pr_number, kind, reviewer, "
                "installation_id, head_sha, base_ref, comment_id, dedupe_key, "
                "payload_json, created_at, max_attempts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    delivery_id,
                    repo,
                    pr_number,
                    kind,
                    reviewer,
                    installation_id,
                    head_sha,
                    base_ref,
                    comment_id,
                    dedupe_key,
                    json.dumps(payload or {}, ensure_ascii=False),
                    timestamp,
                    max_attempts,
                ),
            )
            job_id = cursor.lastrowid
            conn.commit()
        return int(job_id) if job_id is not None else None

    def claim_next(
        self,
        worker_id: str,
        *,
        lease_seconds: float,
        now: float | None = None,
    ) -> Job | None:
        """Claim the oldest queued job and mark it running."""
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            conn.execute(
                "UPDATE jobs SET status = 'running', attempts = attempts + 1, "
                "worker_id = ?, started_at = ?, lease_expires_at = ? WHERE id = ?",
                (worker_id, timestamp, timestamp + lease_seconds, int(row["id"])),
            )
            claimed = conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (int(row["id"]),)
            ).fetchone()
            conn.commit()
        if claimed is None:
            msg = "claimed job disappeared"
            raise StoreError(msg)
        return _row_to_job(claimed)

    def heartbeat(
        self,
        job_id: int,
        *,
        lease_seconds: float,
        now: float | None = None,
    ) -> None:
        """Extend a running job's lease."""
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET lease_expires_at = ? WHERE id = ? AND status = 'running'",
                (timestamp + lease_seconds, job_id),
            )

    def requeue(self, job_id: int, *, error: str | None = None) -> None:
        """Return a running job to the queue for another attempt."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'queued', worker_id = NULL, "
                "lease_expires_at = NULL, error = ? WHERE id = ?",
                (error, job_id),
            )

    def finish(
        self,
        job_id: int,
        status: str,
        *,
        error: str | None = None,
        log_path: str | None = None,
        now: float | None = None,
    ) -> None:
        """Mark a job finished with the given terminal status."""
        if status not in {"done", "failed", "skipped", "cancelled"}:
            msg = f"invalid terminal status: {status}"
            raise StoreError(msg)
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status = ?, finished_at = ?, error = ?, "
                "log_path = COALESCE(?, log_path), lease_expires_at = NULL WHERE id = ?",
                (status, timestamp, error, log_path, job_id),
            )

    def update_pr_meta(
        self,
        job_id: int,
        *,
        head_sha: str,
        base_ref: str,
    ) -> None:
        """Record resolved PR metadata on the job row."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET head_sha = ?, base_ref = ? WHERE id = ?",
                (head_sha, base_ref, job_id),
            )

    def recover_expired_leases(self, *, now: float | None = None) -> int:
        """Requeue or fail jobs whose worker lease expired."""
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, attempts, max_attempts FROM jobs "
                "WHERE status = 'running' AND lease_expires_at IS NOT NULL "
                "AND lease_expires_at < ?",
                (timestamp,),
            ).fetchall()
            for row in rows:
                job_id = int(row["id"])
                if int(row["attempts"]) < int(row["max_attempts"]):
                    conn.execute(
                        "UPDATE jobs SET status = 'queued', worker_id = NULL, "
                        "lease_expires_at = NULL, error = 'worker lease expired' WHERE id = ?",
                        (job_id,),
                    )
                else:
                    conn.execute(
                        "UPDATE jobs SET status = 'failed', finished_at = ?, "
                        "lease_expires_at = NULL, error = 'worker lease expired' WHERE id = ?",
                        (timestamp, job_id),
                    )
        return len(rows)

    def cancel_for_pr(
        self,
        repo: str,
        pr_number: int,
        *,
        reason: str = "pull request closed",
        now: float | None = None,
    ) -> int:
        """Cancel queued jobs for a closed pull request."""
        timestamp = time.time() if now is None else now
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ?, error = ? "
                "WHERE repo = ? AND pr_number = ? AND status = 'queued'",
                (timestamp, reason, repo, pr_number),
            )
            return int(cursor.rowcount)

    def get_job(self, job_id: int) -> Job | None:
        """Return one job by id."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row is not None else None

    def list_jobs(self, *, limit: int = 20) -> list[Job]:
        """Return the most recent jobs."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def stats(self) -> dict[str, Any]:
        """Return queue counts for /healthz and the status command."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
            ).fetchall()
            running = conn.execute(
                "SELECT id, repo, pr_number, kind, reviewer, started_at "
                "FROM jobs WHERE status = 'running' ORDER BY id"
            ).fetchall()
        counts = {str(row["status"]): int(row["n"]) for row in rows}
        return {
            "counts": counts,
            "queued": counts.get("queued", 0),
            "running": [
                {
                    "id": int(row["id"]),
                    "repo": str(row["repo"]),
                    "pr": int(row["pr_number"]),
                    "kind": str(row["kind"]),
                    "reviewer": str(row["reviewer"]),
                    "started_at": row["started_at"],
                }
                for row in running
            ],
        }

    def purge_deliveries(
        self, *, older_than_seconds: float = 7 * 24 * 3600, now: float | None = None
    ) -> int:
        """Drop delivery dedupe records older than GitHub's redelivery window."""
        timestamp = time.time() if now is None else now
        cutoff = timestamp - older_than_seconds
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM deliveries WHERE received_at < ?", (cutoff,)
            )
            return int(cursor.rowcount)
