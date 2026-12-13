"""Auto-rollback advisor (idea #29, ``supernova-rollback``).

Manual rollback already exists (panel ``POST /api/rollback`` and
config-version rollback, CLI ``ipilot rollback``), but nothing connects
a fresh deployment to the health checks that follow it: a bad deploy
just stays bad until a human notices. This module is that missing
decision layer, in the same stance as the self-healing operator (#5)
and the resource-hog guard (#95): it *recommends*, it never executes.

Flow: register a deployment (workload, new version, previous version
or safety-snapshot id to roll back to), then feed health-check results
in the ``MonitoringMixin.run_health_check`` shape during the watch
window. Bounded means, concretely:

- Only failures inside ``WATCH_WINDOW_SECONDS`` after registration
  count; a deployment that survives the window is ``stable`` and later
  failures belong to the self-healing operator, not to rollback.
- ``FAILURE_THRESHOLD`` consecutive failures (default 3) inside the
  window produce exactly one ``rollback`` recommendation naming the
  previous version/snapshot. A pass resets the streak, ``unknown``
  neither counts nor resets.
- One recommendation per deployment, ever: after recommending, the
  deployment is ``rollback-recommended`` and further samples only
  observe. No rollback loops.
- A deployment registered without a previous version/snapshot can
  never be recommended for rollback; it escalates to a human instead
  (you cannot roll back to nothing).
- Workloads in ``AUTO_ROLLBACK_PROTECTED`` escalate instead of
  recommending. ``AUTO_ROLLBACK_ACTION=off`` downgrades every
  recommendation to ``warn-operator``.

Every decision is appended to a per-deployment audit history exposed
via the status route. State is in-memory: an orchestrator restart
forgets watched deployments, the safe direction (no stale rollback).
"""

import logging
import os
import time
import uuid
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("AUTO_ROLLBACK_ENABLED", "false").lower() == "true"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


FAILURE_THRESHOLD = max(1, _env_int("AUTO_ROLLBACK_FAILURE_THRESHOLD", 3))
WATCH_WINDOW_SECONDS = max(1, _env_int("AUTO_ROLLBACK_WATCH_WINDOW_SECONDS", 900))
ACTION = os.getenv("AUTO_ROLLBACK_ACTION", "rollback").lower()
if ACTION not in ("rollback", "off"):
    ACTION = "off"
PROTECTED = {
    part.strip()
    for part in os.getenv("AUTO_ROLLBACK_PROTECTED", "").split(",")
    if part.strip()
}
HISTORY_LIMIT = 50

_PASSED = {"passed", "pass", "healthy", "ok", "up"}
_FAILED = {"failed", "fail", "unhealthy", "critical", "down"}


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("auto_rollback", default=False)
    except Exception:
        return False


class AutoRollbackAdvisor:
    """Watched deployments, failure streaks and audit history."""

    def __init__(self) -> None:
        self._deployments: Dict[str, Dict[str, Any]] = {}

    def register(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        workload_id = str(
            payload.get("workload_id") or payload.get("container_id") or ""
        )
        version = str(payload.get("version") or "")
        if not workload_id or not version:
            return {
                "verdict": "invalid",
                "reason": "Registration needs workload_id and version.",
            }
        now = time.time() if now is None else now
        deployment_id = str(payload.get("deployment_id") or uuid.uuid4().hex[:12])
        if deployment_id in self._deployments:
            return {
                "verdict": "invalid",
                "reason": f"Deployment {deployment_id} already registered.",
            }
        record = {
            "deployment_id": deployment_id,
            "workload_id": workload_id,
            "version": version,
            "previous_version": payload.get("previous_version"),
            "snapshot_id": payload.get("snapshot_id"),
            "registered_at": now,
            "state": "watching",
            "consecutive_failures": 0,
            "history": [],
        }
        self._deployments[deployment_id] = record
        return self._public(
            record,
            verdict="watching",
            action="observe",
            reason="Deployment registered; watching health checks.",
        )

    def evaluate(self, sample: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(sample, dict):
            return {"verdict": "invalid", "recommended_action": "none"}
        deployment_id = str(sample.get("deployment_id") or "")
        raw_status = str(sample.get("status") or "").strip().lower()
        record = self._deployments.get(deployment_id)
        if record is None or not raw_status:
            return {
                "verdict": "invalid",
                "recommended_action": "none",
                "reason": "Sample needs a registered deployment_id and status.",
            }
        now = time.time() if now is None else now
        protected = record["workload_id"] in PROTECTED
        has_target = bool(record["previous_version"] or record["snapshot_id"])

        if record["state"] == "rollback-recommended":
            verdict, action = "rollback-recommended", "observe"
            reason = "Rollback already recommended for this deployment."
        elif now - record["registered_at"] > WATCH_WINDOW_SECONDS:
            record["state"] = "stable"
            verdict, action = "stable", "none"
            reason = (
                "Watch window elapsed without a rollback trigger; "
                "later failures belong to self-healing, not rollback."
            )
        elif raw_status in _PASSED:
            record["consecutive_failures"] = 0
            verdict, action = "watching", "observe"
            reason = "Health check passed; failure streak reset."
        elif raw_status not in _FAILED:
            verdict, action = "unknown", "observe"
            reason = (
                f"Health status {raw_status!r} is not a failure; "
                "streak left unchanged."
            )
        else:
            record["consecutive_failures"] += 1
            failures = record["consecutive_failures"]
            if failures < FAILURE_THRESHOLD:
                verdict, action = "degraded", "observe"
                reason = (
                    f"{failures} consecutive failure(s) after deploy, "
                    f"below the threshold of {FAILURE_THRESHOLD}."
                )
            elif not has_target:
                verdict, action = "escalated", "warn-operator"
                reason = (
                    f"{failures} consecutive failures, but no previous "
                    "version or snapshot was registered: cannot roll "
                    "back to nothing, escalating."
                )
            elif protected:
                verdict, action = "escalated", "warn-operator"
                reason = (
                    f"{failures} consecutive failures, but workload is "
                    "protected: no rollback recommendation."
                )
            elif ACTION == "off":
                verdict, action = "degraded", "warn-operator"
                reason = (
                    f"{failures} consecutive failures; rollback action "
                    "is configured off, warning only."
                )
            else:
                record["state"] = "rollback-recommended"
                verdict, action = "rollback-recommended", "rollback"
                target = record["previous_version"] or record["snapshot_id"]
                reason = (
                    f"{failures} consecutive failures inside the watch "
                    f"window; recommending rollback of "
                    f"{record['version']} to {target}."
                )

        entry = {
            "at": now,
            "status": raw_status,
            "check_type": sample.get("check_type"),
            "error": sample.get("error"),
            "verdict": verdict,
            "recommended_action": action,
            "consecutive_failures": record["consecutive_failures"],
            "reason": reason,
        }
        record["history"] = (record["history"] + [entry])[-HISTORY_LIMIT:]
        result = self._public(record, verdict=verdict, action=action, reason=reason)
        result["protected"] = protected
        return result

    def _public(self, record, verdict, action, reason) -> Dict[str, Any]:
        return {
            "deployment_id": record["deployment_id"],
            "workload_id": record["workload_id"],
            "version": record["version"],
            "previous_version": record["previous_version"],
            "snapshot_id": record["snapshot_id"],
            "state": record["state"],
            "verdict": verdict,
            "recommended_action": action,
            "reason": reason,
            "consecutive_failures": record["consecutive_failures"],
            "failure_threshold": FAILURE_THRESHOLD,
            "watch_window_seconds": WATCH_WINDOW_SECONDS,
        }

    def status(self) -> Dict[str, Any]:
        return {
            "failure_threshold": FAILURE_THRESHOLD,
            "watch_window_seconds": WATCH_WINDOW_SECONDS,
            "action": ACTION,
            "deployments": {
                did: {
                    "workload_id": r["workload_id"],
                    "version": r["version"],
                    "previous_version": r["previous_version"],
                    "snapshot_id": r["snapshot_id"],
                    "state": r["state"],
                    "consecutive_failures": r["consecutive_failures"],
                    "protected": r["workload_id"] in PROTECTED,
                    "history": r["history"][-10:],
                }
                for did, r in sorted(self._deployments.items())
            },
        }


advisor = AutoRollbackAdvisor()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def auto_rollback_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "auto-rollback disabled"}, status=404)
    return web.json_response(advisor.status())


async def auto_rollback_register(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "auto-rollback disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = advisor.register(body)
    status = 400 if result["verdict"] == "invalid" else 201
    return web.json_response(result, status=status)


async def auto_rollback_evaluate(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "auto-rollback disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = advisor.evaluate(body)
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] in ("rollback-recommended", "escalated"):
        status = 422
    else:
        status = 200
    return web.json_response(result, status=status)
