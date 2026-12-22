"""Tests for the SQLite job store."""

from __future__ import annotations

from pathlib import Path

from ame_ai_review_system.server.store import Store


def _store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


def _enqueue(
    store: Store,
    *,
    pr_number: int = 7,
    dedupe_key: str = "AME-Team/demo#7#review#ame-ai-reviewer#sha:" + "a" * 40,
    comment_id: int | None = None,
    max_attempts: int = 2,
) -> int | None:
    return store.enqueue(
        repo="AME-Team/demo",
        pr_number=pr_number,
        kind="review",
        reviewer="ame-ai-reviewer",
        installation_id=99,
        head_sha="a" * 40,
        base_ref="main",
        comment_id=comment_id,
        dedupe_key=dedupe_key,
        max_attempts=max_attempts,
    )


def test_record_delivery_dedupes(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.record_delivery("d1", "pull_request")
    assert not store.record_delivery("d1", "pull_request")
    assert store.record_delivery("", "pull_request")


def test_enqueue_dedupes_active_jobs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    job_id = _enqueue(store)
    assert job_id is not None
    assert _enqueue(store) is None


def test_enqueue_supersedes_queued_jobs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = _enqueue(store)
    assert first is not None
    second = _enqueue(store, dedupe_key="key2", comment_id=123)
    assert second is not None
    job = store.get_job(first)
    assert job is not None
    assert job.status == "cancelled"


def test_claim_next_and_finish(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _enqueue(store)
    claimed = store.claim_next("worker-1", lease_seconds=60)
    assert claimed is not None
    assert claimed.status == "running"
    assert claimed.attempts == 1
    assert store.claim_next("worker-2", lease_seconds=60) is None
    store.finish(claimed.id, "done", log_path="/tmp/x.log")
    job = store.get_job(claimed.id)
    assert job is not None
    assert job.status == "done"
    assert job.log_path == "/tmp/x.log"


def test_expired_lease_requeues_then_fails(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _enqueue(store, max_attempts=2)
    first = store.claim_next("w", lease_seconds=10, now=100.0)
    assert first is not None
    assert store.recover_expired_leases(now=50.0) == 0
    assert store.recover_expired_leases(now=200.0) == 1
    job = store.get_job(first.id)
    assert job is not None
    assert job.status == "queued"
    second = store.claim_next("w2", lease_seconds=10, now=300.0)
    assert second is not None
    assert second.attempts == 2
    assert store.recover_expired_leases(now=400.0) == 1
    job = store.get_job(first.id)
    assert job is not None
    assert job.status == "failed"


def test_requeue_keeps_attempts(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _enqueue(store)
    claimed = store.claim_next("w", lease_seconds=60)
    assert claimed is not None
    store.requeue(claimed.id, error="boom")
    job = store.get_job(claimed.id)
    assert job is not None
    assert job.status == "queued"
    assert job.attempts == 1
    again = store.claim_next("w", lease_seconds=60)
    assert again is not None
    assert again.attempts == 2


def test_cancel_for_pr(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _enqueue(store)
    _enqueue(store, pr_number=8, dedupe_key="key8")
    assert store.cancel_for_pr("AME-Team/demo", 7) == 1
    assert store.stats()["counts"] == {"cancelled": 1, "queued": 1}


def test_stats_and_list_jobs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _enqueue(store)
    claimed = store.claim_next("w", lease_seconds=60)
    assert claimed is not None
    stats = store.stats()
    assert stats["running"][0]["id"] == claimed.id
    assert stats["queued"] == 0
    jobs = store.list_jobs(limit=5)
    assert len(jobs) == 1
    assert jobs[0].repo == "AME-Team/demo"


def test_purge_deliveries(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_delivery("old", "pull_request", now=0.0)
    store.record_delivery("new", "pull_request", now=1000.0)
    assert store.purge_deliveries(older_than_seconds=100, now=1050.0) == 1
    assert not store.record_delivery("new", "pull_request")
    assert store.record_delivery("old", "pull_request")
