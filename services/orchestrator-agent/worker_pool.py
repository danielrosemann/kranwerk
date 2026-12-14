"""Bounded worker pool for background jobs (idea #83).

#83 (``droid-army-worker-pool``): a droid army does all background
work. Today background work has no shared queue at all: cron jobs
(#45) bookkeep their own runs, webhooks retry in an ad-hoc loop, and
nothing bounds how many builds/backups/maintenance jobs run at once
or keeps a traceable log per job. Two backups and a build can start
simultaneously on the same host and nobody can answer afterwards
which job ran when, on which worker, and how it ended.

Model: a bounded, JSON-persisted job queue. Jobs carry a ``kind``
(build/backup/maintenance/custom), a ``target`` identifier naming
what an external worker executes (never a shell string), a priority
and an optional dedupe key. Workers claim the next eligible job;
claiming respects a global concurrency limit and per-kind limits,
so e.g. at most one backup runs at a time while builds may run two
wide. A claim is a lease: heartbeats extend it, an expired lease is
reaped back into the queue (or dead-lettered once attempts run
out). Failures retry with exponential backoff up to ``max_attempts``
and then land in ``dead`` with their log intact. Every job keeps a
capped log so its history stays answerable.

Deliberately no execution here: this module queues, leases and
bookkeeps; running builds/backups belongs to authenticated workers
that claim jobs, mirroring the cron registry (#45).
"""

import json
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("WORKER_POOL_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv("WORKER_POOL_STORE", "worker_pool.json")

KINDS = ("build", "backup", "maintenance", "custom")
DEFAULT_GLOBAL_LIMIT = 4
DEFAULT_KIND_LIMITS = {"build": 2, "backup": 1, "maintenance": 1, "custom": 2}
DEFAULT_QUEUE_LIMIT = 100
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_LEASE_SECONDS = 300
MAX_JOBS_KEPT = 200
MAX_LOG_LINES = 50
MAX_LOG_LINE_CHARS = 500
BACKOFF_BASE_SECONDS = 30
BACKOFF_CAP_SECONDS = 900


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("worker_pool", default=False)
    except Exception:
        return False


class WorkerPool:
    def __init__(
        self,
        store_path: Optional[str] = None,
        global_limit: Optional[int] = None,
        kind_limits: Optional[Dict[str, int]] = None,
        queue_limit: Optional[int] = None,
        lease_seconds: Optional[int] = None,
    ) -> None:
        self._store_path = store_path or STORE_PATH
        self._global_limit = global_limit or _env_int(
            "WORKER_POOL_GLOBAL_LIMIT", DEFAULT_GLOBAL_LIMIT
        )
        self._kind_limits = dict(DEFAULT_KIND_LIMITS)
        if kind_limits:
            self._kind_limits.update(kind_limits)
        self._queue_limit = queue_limit or _env_int(
            "WORKER_POOL_QUEUE_LIMIT", DEFAULT_QUEUE_LIMIT
        )
        self._lease_seconds = lease_seconds or _env_int(
            "WORKER_POOL_LEASE_SECONDS", DEFAULT_LEASE_SECONDS
        )
        self._jobs: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self._store_path, encoding="utf-8") as fh:
                self._jobs = json.load(fh).get("jobs", [])
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        tmp = self._store_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"jobs": self._jobs}, fh)
            os.replace(tmp, self._store_path)
        except OSError:
            logger.warning("worker_pool: could not persist", exc_info=True)

    def _trim(self) -> None:
        # Never drop active work; trim oldest finished jobs first.
        while len(self._jobs) > MAX_JOBS_KEPT:
            idx = next(
                (
                    i
                    for i, j in enumerate(self._jobs)
                    if j["status"] in ("done", "dead", "cancelled")
                ),
                None,
            )
            if idx is None:
                break
            self._jobs.pop(idx)

    @staticmethod
    def _log(job: Dict[str, Any], line: str, now: float) -> None:
        job["log"].append({"at": int(now), "line": str(line)[:MAX_LOG_LINE_CHARS]})
        job["log"] = job["log"][-MAX_LOG_LINES:]

    def enqueue(
        self, spec: Dict[str, Any], now: Optional[float] = None
    ) -> Dict[str, Any]:
        now = time.time() if now is None else now
        kind = spec.get("kind")
        target = spec.get("target")
        if kind not in KINDS:
            return {"error": f"kind must be one of {', '.join(KINDS)}."}
        if not isinstance(target, str) or not target.strip():
            return {"error": "target required."}
        priority = spec.get("priority", 0)
        max_attempts = spec.get("max_attempts", DEFAULT_MAX_ATTEMPTS)
        if not isinstance(priority, int) or isinstance(priority, bool):
            return {"error": "priority must be an integer."}
        if (
            not isinstance(max_attempts, int)
            or isinstance(max_attempts, bool)
            or not 1 <= max_attempts <= 10
        ):
            return {"error": "max_attempts must be between 1 and 10."}
        dedupe_key = spec.get("dedupe_key")
        if dedupe_key is not None and not isinstance(dedupe_key, str):
            return {"error": "dedupe_key must be a string."}
        active = [j for j in self._jobs if j["status"] in ("queued", "running")]
        if dedupe_key and any(j.get("dedupe_key") == dedupe_key for j in active):
            return {"error": "duplicate active job for dedupe_key.", "duplicate": True}
        if len([j for j in active if j["status"] == "queued"]) >= self._queue_limit:
            return {"error": "queue full.", "queue_full": True}
        job = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "target": target.strip(),
            "priority": priority,
            "dedupe_key": dedupe_key,
            "status": "queued",
            "attempts": 0,
            "max_attempts": max_attempts,
            "worker": None,
            "enqueued_at": int(now),
            "available_at": int(now),
            "lease_expires_at": None,
            "finished_at": None,
            "log": [],
        }
        self._log(job, f"enqueued {kind} job for {job['target']}", now)
        self._jobs.append(job)
        self._trim()
        self._save()
        return {"job": job}

    def _reap(self, now: float) -> None:
        for job in self._jobs:
            if (
                job["status"] == "running"
                and job["lease_expires_at"] is not None
                and job["lease_expires_at"] <= now
            ):
                self._log(job, f"lease expired (worker {job['worker']})", now)
                job["worker"] = None
                job["lease_expires_at"] = None
                if job["attempts"] >= job["max_attempts"]:
                    job["status"] = "dead"
                    job["finished_at"] = int(now)
                    self._log(job, "dead: attempts exhausted", now)
                else:
                    job["status"] = "queued"
                    job["available_at"] = int(now)

    def claim(
        self, worker: Any, kinds: Any = None, now: Optional[float] = None
    ) -> Dict[str, Any]:
        now = time.time() if now is None else now
        if not isinstance(worker, str) or not worker.strip():
            return {"error": "worker required."}
        if kinds is not None and (
            not isinstance(kinds, list) or any(k not in KINDS for k in kinds)
        ):
            return {"error": f"kinds must be a list drawn from {', '.join(KINDS)}."}
        self._reap(now)
        running = [j for j in self._jobs if j["status"] == "running"]
        if len(running) >= self._global_limit:
            self._save()
            return {"job": None, "reason": "global concurrency limit reached"}
        per_kind: Dict[str, int] = {}
        for job in running:
            per_kind[job["kind"]] = per_kind.get(job["kind"], 0) + 1
        eligible = [
            j
            for j in self._jobs
            if j["status"] == "queued"
            and j["available_at"] <= now
            and (kinds is None or j["kind"] in kinds)
            and per_kind.get(j["kind"], 0) < self._kind_limits.get(j["kind"], 1)
        ]
        if not eligible:
            self._save()
            return {"job": None, "reason": "no eligible job"}
        eligible.sort(key=lambda j: (-j["priority"], j["enqueued_at"]))
        job = eligible[0]
        job["status"] = "running"
        job["worker"] = worker.strip()
        job["attempts"] += 1
        job["lease_expires_at"] = int(now + self._lease_seconds)
        self._log(job, f"claimed by {job['worker']} (attempt {job['attempts']})", now)
        self._save()
        return {"job": job}

    def _owned(self, job_id: Any, worker: Any) -> Optional[Dict[str, Any]]:
        for job in self._jobs:
            if job["id"] == job_id:
                if job["status"] != "running" or job["worker"] != worker:
                    return None
                return job
        return None

    def heartbeat(
        self, job_id: Any, worker: Any, now: Optional[float] = None
    ) -> Dict[str, Any]:
        now = time.time() if now is None else now
        job = self._owned(job_id, worker)
        if job is None:
            return {"error": "job not running under this worker."}
        job["lease_expires_at"] = int(now + self._lease_seconds)
        self._save()
        return {"job": job}

    def report(
        self,
        job_id: Any,
        worker: Any,
        outcome: Any,
        log_line: Any = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        now = time.time() if now is None else now
        if outcome not in ("done", "failed"):
            return {"error": "outcome must be done or failed."}
        job = self._owned(job_id, worker)
        if job is None:
            return {"error": "job not running under this worker."}
        if log_line:
            self._log(job, str(log_line), now)
        job["worker"] = None
        job["lease_expires_at"] = None
        if outcome == "done":
            job["status"] = "done"
            job["finished_at"] = int(now)
            self._log(job, "done", now)
        elif job["attempts"] >= job["max_attempts"]:
            job["status"] = "dead"
            job["finished_at"] = int(now)
            self._log(job, "dead: attempts exhausted", now)
        else:
            backoff = min(
                BACKOFF_CAP_SECONDS,
                BACKOFF_BASE_SECONDS * (2 ** (job["attempts"] - 1)),
            )
            job["status"] = "queued"
            job["available_at"] = int(now + backoff)
            self._log(job, f"failed; retry in {backoff}s", now)
        self._trim()
        self._save()
        return {"job": job}

    def cancel(self, job_id: Any, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        for job in self._jobs:
            if job["id"] == job_id:
                if job["status"] != "queued":
                    return {"error": "only queued jobs can be cancelled."}
                job["status"] = "cancelled"
                job["finished_at"] = int(now)
                self._log(job, "cancelled while queued", now)
                self._save()
                return {"job": job}
        return {"error": "unknown job."}

    def status(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        self._reap(now)
        counts: Dict[str, int] = {}
        running_by_kind: Dict[str, int] = {}
        for job in self._jobs:
            counts[job["status"]] = counts.get(job["status"], 0) + 1
            if job["status"] == "running":
                running_by_kind[job["kind"]] = running_by_kind.get(job["kind"], 0) + 1
        self._save()
        return {
            "global_limit": self._global_limit,
            "kind_limits": self._kind_limits,
            "queue_limit": self._queue_limit,
            "lease_seconds": self._lease_seconds,
            "counts": dict(sorted(counts.items())),
            "running_by_kind": dict(sorted(running_by_kind.items())),
        }

    def jobs(self, status: Optional[str] = None) -> Dict[str, Any]:
        selected = [j for j in self._jobs if status is None or j["status"] == status]
        return {"jobs": list(reversed(selected))}


pool = WorkerPool()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _disabled() -> Any:
    from aiohttp import web

    return web.json_response({"error": "worker-pool disabled"}, status=404)


async def pool_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(pool.status())


async def pool_enqueue(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = pool.enqueue(body)
    if "error" in result:
        status = 409 if result.get("duplicate") or result.get("queue_full") else 400
        return web.json_response(result, status=status)
    return web.json_response(result, status=201)


async def pool_claim(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = pool.claim(body.get("worker"), body.get("kinds"))
    return web.json_response(result, status=400 if "error" in result else 200)


async def pool_report(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    if body.get("outcome") == "heartbeat":
        result = pool.heartbeat(request.match_info["job_id"], body.get("worker"))
    else:
        result = pool.report(
            request.match_info["job_id"],
            body.get("worker"),
            body.get("outcome"),
            body.get("log"),
        )
    return web.json_response(result, status=400 if "error" in result else 200)


async def pool_cancel(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    result = pool.cancel(request.match_info["job_id"])
    return web.json_response(result, status=400 if "error" in result else 200)


async def pool_jobs(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(pool.jobs(request.query.get("status")))
