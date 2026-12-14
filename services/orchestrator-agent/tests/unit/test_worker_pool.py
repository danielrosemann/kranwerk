"""Tests for the bounded worker pool (idea #83)."""

from worker_pool import WorkerPool


def _pool(tmp_path, **kwargs):
    return WorkerPool(store_path=str(tmp_path / "pool.json"), **kwargs)


def _enqueue(pool, kind="build", target="app", now=1000.0, **extra):
    result = pool.enqueue({"kind": kind, "target": target, **extra}, now=now)
    assert "job" in result, result
    return result["job"]


def test_enqueue_claim_done_with_log(tmp_path):
    pool = _pool(tmp_path)
    job = _enqueue(pool)
    claimed = pool.claim("droid-1", now=1001.0)["job"]
    assert claimed["id"] == job["id"]
    assert claimed["attempts"] == 1
    done = pool.report(job["id"], "droid-1", "done", "built ok", now=1010.0)["job"]
    assert done["status"] == "done"
    lines = [entry["line"] for entry in done["log"]]
    assert "built ok" in lines and lines[-1] == "done"


def test_per_kind_limit_blocks_second_backup(tmp_path):
    pool = _pool(tmp_path)
    _enqueue(pool, kind="backup", target="db")
    _enqueue(pool, kind="backup", target="files")
    build = _enqueue(pool, kind="build", target="app")
    assert pool.claim("droid-1", now=1001.0)["job"]["kind"] == "backup"
    # Backup limit is 1, so the next claim skips to the build.
    assert pool.claim("droid-2", now=1002.0)["job"]["id"] == build["id"]
    assert pool.claim("droid-3", now=1003.0)["job"] is None


def test_global_limit_and_priority(tmp_path):
    pool = _pool(tmp_path, global_limit=1)
    _enqueue(pool, target="low", priority=0)
    high = _enqueue(pool, target="high", priority=5)
    assert pool.claim("droid-1", now=1001.0)["job"]["id"] == high["id"]
    blocked = pool.claim("droid-2", now=1002.0)
    assert blocked["job"] is None
    assert "global" in blocked["reason"]


def test_dedupe_and_queue_limit(tmp_path):
    pool = _pool(tmp_path, queue_limit=1)
    _enqueue(pool, dedupe_key="backup:db")
    duplicate = pool.enqueue(
        {"kind": "backup", "target": "db", "dedupe_key": "backup:db"}, now=1001.0
    )
    assert duplicate.get("duplicate") is True
    full = pool.enqueue({"kind": "build", "target": "app"}, now=1002.0)
    assert full.get("queue_full") is True


def test_failure_retries_with_backoff_then_dead(tmp_path):
    pool = _pool(tmp_path)
    job = _enqueue(pool, max_attempts=2)
    pool.claim("droid-1", now=1000.0)
    failed = pool.report(job["id"], "droid-1", "failed", "boom", now=1005.0)["job"]
    assert failed["status"] == "queued"
    assert failed["available_at"] == 1035
    assert pool.claim("droid-1", now=1034.0)["job"] is None
    pool.claim("droid-1", now=1035.0)
    dead = pool.report(job["id"], "droid-1", "failed", now=1040.0)["job"]
    assert dead["status"] == "dead"
    assert any("boom" in entry["line"] for entry in dead["log"])


def test_expired_lease_is_reaped_and_heartbeat_extends(tmp_path):
    pool = _pool(tmp_path, lease_seconds=60)
    job = _enqueue(pool)
    pool.claim("droid-1", now=1000.0)
    pool.heartbeat(job["id"], "droid-1", now=1050.0)
    assert pool.status(now=1100.0)["counts"] == {"running": 1}
    # Lease now expires at 1110; after that the job is claimable again.
    reclaimed = pool.claim("droid-2", now=1111.0)["job"]
    assert reclaimed["id"] == job["id"]
    assert reclaimed["attempts"] == 2
    assert any("lease expired" in e["line"] for e in reclaimed["log"])


def test_wrong_worker_cannot_report_and_cancel(tmp_path):
    pool = _pool(tmp_path)
    job = _enqueue(pool)
    pool.claim("droid-1", now=1000.0)
    assert "error" in pool.report(job["id"], "droid-2", "done", now=1001.0)
    assert "error" in pool.cancel(job["id"], now=1001.0)
    queued = _enqueue(pool, target="other")
    assert pool.cancel(queued["id"], now=1002.0)["job"]["status"] == "cancelled"


def test_invalid_specs_and_status(tmp_path):
    pool = _pool(tmp_path)
    assert "error" in pool.enqueue({"kind": "shell", "target": "rm -rf"}, now=1000.0)
    assert "error" in pool.enqueue({"kind": "build"}, now=1000.0)
    assert "error" in pool.enqueue(
        {"kind": "build", "target": "app", "max_attempts": 99}, now=1000.0
    )
    _enqueue(pool, kind="maintenance", target="prune")
    status = pool.status(now=1001.0)
    assert status["counts"] == {"queued": 1}
    assert status["kind_limits"]["backup"] == 1
