"""Deployment state machine (idea #56, ``schrodingers-deployment``).

A deployment can look successful and failed at the same time: the API
says ``deployed``, the container is crash-looping, the health check
times out. Today nothing reconciles those signals — each surface
shows its own truth. This module defines one explicit state machine
and resolves contradictory signal sets into a single state, naming
the conflict instead of hiding it.

States: ``pending`` -> ``deploying`` -> ``verifying`` -> ``healthy``,
with ``degraded``, ``failed``, ``rolled-back`` and ``unknown`` as the
honest side exits. Transitions are validated: illegal jumps (e.g.
``healthy`` straight to ``deploying`` without a new deployment, or
anything out of the terminal ``rolled-back``) are rejected with a
reason, never silently applied.

Signal reconciliation (``resolve``) takes the three signal sources
the idea names — API result, container status, health check — and
applies fixed precedence, most-grounded first:

1. Container exited/crash-looping beats everything: ``failed``.
2. Health check failed beats API success: ``degraded`` (or
   ``failed`` once the caller marks failures as sustained).
3. API failure with a healthy container+check is a conflict:
   ``unknown`` with the contradiction spelled out — Schrödinger's
   deployment, resolved by admitting it.
4. All green: ``healthy``. Missing signals: ``unknown``, never
   guessed healthy.

Every transition and resolution is appended to a per-deployment
audit history. Advisory only, like the rest of the campaign: this
machine describes state, it does not deploy, restart or roll back.
State is in-memory; a restart forgets deployments (``unknown`` is
the safe answer for anything not re-registered).
"""

import logging
import os
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("DEPLOYMENT_STATE_ENABLED", "false").lower() == "true"

STATES = {
    "pending",
    "deploying",
    "verifying",
    "healthy",
    "degraded",
    "failed",
    "rolled-back",
    "unknown",
}

# Legal transitions. Terminal: rolled-back. failed may retry via a
# fresh deploying; healthy may degrade/fail or start verifying again
# after a config change, but never jump straight to deploying.
TRANSITIONS: Dict[str, set] = {
    "pending": {"deploying", "failed", "unknown"},
    "deploying": {"verifying", "failed", "unknown"},
    "verifying": {"healthy", "degraded", "failed", "unknown"},
    "healthy": {"verifying", "degraded", "failed", "rolled-back", "unknown"},
    "degraded": {"verifying", "healthy", "failed", "rolled-back", "unknown"},
    "failed": {"deploying", "rolled-back", "unknown"},
    "rolled-back": set(),
    "unknown": {
        "pending",
        "deploying",
        "verifying",
        "healthy",
        "degraded",
        "failed",
        "rolled-back",
    },
}

_CONTAINER_DEAD = {"exited", "dead", "crashloop", "crash-looping", "oom-killed"}
_CONTAINER_OK = {"running", "healthy", "up"}
_HEALTH_OK = {"passed", "pass", "healthy", "ok", "up"}
_HEALTH_BAD = {"failed", "fail", "unhealthy", "critical", "down"}
_API_OK = {"success", "succeeded", "deployed", "ok", "completed"}
_API_BAD = {"failed", "failure", "error", "rejected"}

HISTORY_LIMIT = 50


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("deployment_state", default=False)
    except Exception:
        return False


def resolve_signals(signals: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve API/container/health signals into one state."""
    api = str(signals.get("api") or "").strip().lower()
    container = str(signals.get("container") or "").strip().lower()
    health = str(signals.get("health") or "").strip().lower()
    sustained = bool(signals.get("sustained_failure"))

    if container in _CONTAINER_DEAD:
        conflict = api in _API_OK or health in _HEALTH_OK
        return {
            "state": "failed",
            "conflict": conflict,
            "reason": (
                f"Container is {container}; that beats "
                + (
                    "the green API/health signals."
                    if conflict
                    else "all other signals."
                )
            ),
        }
    if health in _HEALTH_BAD:
        state = "failed" if sustained else "degraded"
        return {
            "state": state,
            "conflict": api in _API_OK,
            "reason": (
                "Health check failed"
                + (" sustained" if sustained else "")
                + (" despite API success." if api in _API_OK else ".")
            ),
        }
    if api in _API_BAD and container in _CONTAINER_OK and health in _HEALTH_OK:
        return {
            "state": "unknown",
            "conflict": True,
            "reason": (
                "API reports failure but container and health check are "
                "green; contradictory signals, refusing to guess."
            ),
        }
    if api in _API_BAD:
        return {
            "state": "failed",
            "conflict": False,
            "reason": "API reports failure and nothing contradicts it.",
        }
    if container in _CONTAINER_OK and health in _HEALTH_OK:
        return {
            "state": "healthy",
            "conflict": False,
            "reason": "Container running and health check passed.",
        }
    if api in _API_OK and not container and not health:
        return {
            "state": "verifying",
            "conflict": False,
            "reason": "API succeeded; container/health signals still missing.",
        }
    return {
        "state": "unknown",
        "conflict": False,
        "reason": "Signals missing or unrecognised; not guessing healthy.",
    }


class DeploymentStateMachine:
    """Per-deployment state, validated transitions, audit history."""

    def __init__(self) -> None:
        self._deployments: Dict[str, Dict[str, Any]] = {}

    def transition(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        deployment_id = str(payload.get("deployment_id") or "")
        target = str(payload.get("to") or payload.get("state") or "").lower()
        if not deployment_id or target not in STATES:
            return {
                "verdict": "invalid",
                "reason": "Needs deployment_id and a known target state.",
            }
        now = time.time() if now is None else now
        record = self._deployments.setdefault(
            deployment_id,
            {"state": "pending", "history": [], "registered_at": now},
        )
        current = record["state"]
        if target != current and target not in TRANSITIONS[current]:
            return {
                "verdict": "rejected",
                "deployment_id": deployment_id,
                "state": current,
                "reason": (
                    f"Illegal transition {current} -> {target}; "
                    f"legal: {sorted(TRANSITIONS[current]) or 'none (terminal)'}."
                ),
            }
        record["state"] = target
        entry = {
            "at": now,
            "from": current,
            "to": target,
            "reason": payload.get("reason"),
        }
        record["history"] = (record["history"] + [entry])[-HISTORY_LIMIT:]
        return {
            "verdict": "ok",
            "deployment_id": deployment_id,
            "state": target,
            "previous_state": current,
        }

    def resolve(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        deployment_id = str(payload.get("deployment_id") or "")
        if not deployment_id:
            return {"verdict": "invalid", "reason": "Needs deployment_id."}
        now = time.time() if now is None else now
        resolved = resolve_signals(payload)
        record = self._deployments.setdefault(
            deployment_id,
            {"state": "pending", "history": [], "registered_at": now},
        )
        current = record["state"]
        target = resolved["state"]
        applied = target == current or target in TRANSITIONS[current]
        if applied:
            record["state"] = target
        entry = {
            "at": now,
            "from": current,
            "to": target if applied else current,
            "signals": {k: payload.get(k) for k in ("api", "container", "health")},
            "conflict": resolved["conflict"],
            "reason": resolved["reason"]
            + (
                ""
                if applied
                else f" (transition {current} -> {target} illegal, kept {current})"
            ),
        }
        record["history"] = (record["history"] + [entry])[-HISTORY_LIMIT:]
        return {
            "verdict": "ok" if applied else "rejected",
            "deployment_id": deployment_id,
            "state": record["state"],
            "resolved_state": target,
            "conflict": resolved["conflict"],
            "reason": entry["reason"],
        }

    def status(self) -> Dict[str, Any]:
        return {
            "states": sorted(STATES),
            "transitions": {k: sorted(v) for k, v in sorted(TRANSITIONS.items())},
            "deployments": {
                did: {"state": r["state"], "history": r["history"][-10:]}
                for did, r in sorted(self._deployments.items())
            },
        }


machine = DeploymentStateMachine()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def deployment_state_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "deployment-state disabled"}, status=404)
    return web.json_response(machine.status())


async def deployment_state_transition(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "deployment-state disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = machine.transition(body)
    status = {"ok": 200, "rejected": 409}.get(result["verdict"], 400)
    return web.json_response(result, status=status)


async def deployment_state_resolve(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "deployment-state disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = machine.resolve(body)
    status = {"ok": 200, "rejected": 409}.get(result["verdict"], 400)
    return web.json_response(result, status=status)
