"""Transporter zero-downtime deploy planner (idea #73).

#73 (``transporter-zero-downtime-deploy``): a transporter replaces a
running system without interrupting it. Today nothing in the
orchestrator plans a deployment that way: there is no rolling or
blue/green logic, no readiness gate for a new version, and no
defined rollback path — the only "readiness" in the codebase is the
orchestrator's own ``/ready`` probe, and the only "rolling update"
is a joke in the fleet module. A deploy replaces what runs and
hopes; if the new version never becomes healthy, users notice
before anyone has decided what "back" means.

This module is the planning and gating layer, in the same advisory
split as the rest of the campaign:

* ``plan`` turns (service, current version, target version,
  replicas, strategy) into an ordered step list. Rolling deploys
  surge: new replicas start and pass a readiness gate *before* old
  ones drain, so the available count never drops below the replica
  count. Blue/green starts the full green set beside blue, gates
  it, switches traffic, and keeps blue alive for a rollback window
  before retiring it. A single-replica rolling deploy cannot be
  zero-downtime and says so instead of pretending.
* ``evaluate`` judges the readiness observations of one gate:
  ``proceed`` only after the required streak of consecutive passes,
  ``wait`` while the gate is undecided, and
  ``rollback_recommended`` when the timeout expires without the
  streak, failures streak too long, or the observed error rate
  breaches its threshold on enough samples. The rollback target is
  always named (the current version), never implied.

Honest limit: it executes nothing. Starting containers, shifting
traffic and draining connections stay with the deployment path;
wiring a plan into ``deployment_apply`` is the separate, audited
follow-up. The verdicts are for that caller to gate on.
"""

import logging
import os
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("TRANSPORTER_DEPLOY_ENABLED", "false").lower() == "true"

MAX_REPLICAS = 100
MAX_CHECKS = 500
HISTORY_LIMIT = 100
STRATEGIES = ("rolling", "blue_green")
DEFAULT_READINESS_REQUIRED = 3
DEFAULT_READINESS_TIMEOUT_S = 300.0
DEFAULT_ROLLBACK_WINDOW_S = 600.0
DEFAULT_MAX_CONSECUTIVE_FAILURES = 3
DEFAULT_ERROR_RATE_THRESHOLD = 0.05
DEFAULT_ERROR_MIN_SAMPLES = 20

_history: List[Dict[str, Any]] = []


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("transporter_deploy", default=False)
    except Exception:
        return False


def _invalid(reason: str) -> Dict[str, Any]:
    return {"verdict": "invalid", "reason": reason}


def _int_field(
    payload: Dict[str, Any], name: str, default: int, low: int, high: int
) -> Optional[int]:
    value = payload.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return min(max(value, low), high)


def _float_field(
    payload: Dict[str, Any], name: str, default: float, low: float, high: float
) -> Optional[float]:
    value = payload.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return min(max(float(value), low), high)


def _record(kind: str, result: Dict[str, Any], now: float) -> None:
    _history.append(
        {
            "kind": kind,
            "at": now,
            "service": result.get("service"),
            "verdict": result.get("verdict"),
        }
    )
    del _history[:-HISTORY_LIMIT]


def plan(payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Build an ordered zero-downtime deploy plan; executes nothing."""
    if not isinstance(payload, dict):
        return _invalid("Body must be an object.")
    service = str(payload.get("service") or "").strip()
    current = str(payload.get("current_version") or "").strip()
    target = str(payload.get("target_version") or "").strip()
    if not service or not current or not target:
        return _invalid("Needs service, current_version and target_version.")
    if current == target:
        return _invalid("current_version and target_version are identical.")
    replicas = _int_field(payload, "replicas", 1, 1, MAX_REPLICAS)
    if replicas is None:
        return _invalid("replicas must be an integer.")
    strategy = str(payload.get("strategy") or "").strip().lower()
    if not strategy:
        strategy = "blue_green" if replicas == 1 else "rolling"
    if strategy not in STRATEGIES:
        return _invalid(f"strategy must be one of {list(STRATEGIES)}.")
    batch = _int_field(payload, "max_unavailable", 1, 1, MAX_REPLICAS)
    required = _int_field(
        payload, "readiness_required", DEFAULT_READINESS_REQUIRED, 1, 10
    )
    timeout_s = _float_field(
        payload, "readiness_timeout_s", DEFAULT_READINESS_TIMEOUT_S, 1.0, 86400.0
    )
    window_s = _float_field(
        payload, "rollback_window_s", DEFAULT_ROLLBACK_WINDOW_S, 0.0, 86400.0
    )
    if batch is None or required is None or timeout_s is None or window_s is None:
        return _invalid("Numeric plan fields must be numbers.")
    batch = min(batch, replicas)

    warnings: List[str] = []
    if strategy == "rolling" and replicas == 1:
        warnings.append(
            "Single-replica rolling deploy cannot be zero-downtime: "
            "the only replica is replaced. Use blue_green."
        )
    if strategy == "rolling" and batch >= replicas and replicas > 1:
        warnings.append(
            "max_unavailable covers every replica; batches surge "
            "start-first, but a failed gate leaves no old replica "
            "untouched. Prefer a smaller batch."
        )
    if payload.get("stateful") and not str(payload.get("snapshot_id") or "").strip():
        warnings.append(
            "Stateful service without a snapshot_id: the rollback "
            "path restores the version, not the data."
        )

    gate = {
        "readiness_required_consecutive_passes": required,
        "readiness_timeout_s": timeout_s,
        "on_gate_failure": "rollback_recommended",
    }
    steps: List[Dict[str, Any]] = []

    def step(action: str, detail: str, **extra: Any) -> None:
        entry = {"seq": len(steps) + 1, "action": action, "detail": detail}
        entry.update(extra)
        steps.append(entry)

    if strategy == "blue_green":
        step(
            "start_green",
            f"Start {replicas} replica(s) of {target} beside {current}; "
            "blue keeps serving all traffic.",
            replicas=replicas,
            version=target,
        )
        step(
            "readiness_gate",
            "Green must pass the readiness gate before any traffic moves.",
            **gate,
        )
        step(
            "switch_traffic",
            f"Shift all traffic from {current} to {target} in one move.",
        )
        step(
            "rollback_window",
            f"Keep {current} running for {window_s:g}s; switching back "
            "is the rollback, no redeploy needed.",
            window_s=window_s,
        )
        step(
            "retire_blue",
            f"Stop the {current} replica(s) only after the window "
            "passes without a rollback recommendation.",
            version=current,
        )
        min_available = replicas
        max_total = replicas * 2
    else:
        remaining = replicas
        batch_no = 0
        while remaining > 0:
            size = min(batch, remaining)
            batch_no += 1
            step(
                "start_new",
                f"Batch {batch_no}: start {size} replica(s) of {target} "
                f"beside the {remaining} old one(s) still serving.",
                batch=batch_no,
                replicas=size,
                version=target,
            )
            step(
                "readiness_gate",
                f"Batch {batch_no} must pass the readiness gate before "
                "old replicas drain.",
                batch=batch_no,
                **gate,
            )
            step(
                "shift_traffic",
                f"Batch {batch_no}: move traffic to the new replica(s), "
                "then drain and stop the same number of old ones.",
                batch=batch_no,
                replicas=size,
            )
            remaining -= size
        step(
            "verify",
            f"All {replicas} replica(s) run {target}; watch the error "
            f"rate for {window_s:g}s before calling the deploy done.",
            window_s=window_s,
        )
        min_available = replicas
        max_total = replicas + batch

    result = {
        "verdict": "warn" if warnings else "ready",
        "service": service,
        "strategy": strategy,
        "current_version": current,
        "target_version": target,
        "replicas": replicas,
        "zero_downtime": not (strategy == "rolling" and replicas == 1),
        "min_available_replicas": min_available,
        "max_total_replicas": max_total,
        "rollback_target": current,
        "warnings": warnings,
        "steps": steps,
        "note": (
            "Plan only: nothing is started, shifted or stopped by "
            "this module. Wiring into the deployment path is the "
            "separate follow-up."
        ),
    }
    _record("plan", result, time.time() if now is None else now)
    return result


def evaluate(payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Judge one readiness gate from its observations."""
    if not isinstance(payload, dict):
        return _invalid("Body must be an object.")
    service = str(payload.get("service") or "").strip()
    if not service:
        return _invalid("Needs a service name.")
    checks = payload.get("checks")
    if not isinstance(checks, list) or len(checks) > MAX_CHECKS:
        return _invalid(f"checks must be a list of at most {MAX_CHECKS}.")
    outcomes: List[bool] = []
    for check in checks:
        if isinstance(check, bool):
            outcomes.append(check)
        elif isinstance(check, str) and check.strip().lower() in (
            "pass",
            "fail",
        ):
            outcomes.append(check.strip().lower() == "pass")
        else:
            return _invalid("Each check must be a bool or 'pass'/'fail'.")
    required = _int_field(
        payload, "readiness_required", DEFAULT_READINESS_REQUIRED, 1, 10
    )
    max_fail_streak = _int_field(
        payload,
        "max_consecutive_failures",
        DEFAULT_MAX_CONSECUTIVE_FAILURES,
        1,
        50,
    )
    timeout_s = _float_field(
        payload, "readiness_timeout_s", DEFAULT_READINESS_TIMEOUT_S, 1.0, 86400.0
    )
    elapsed_s = _float_field(payload, "elapsed_s", 0.0, 0.0, 86400.0)
    if (
        required is None
        or max_fail_streak is None
        or timeout_s is None
        or elapsed_s is None
    ):
        return _invalid("Numeric gate fields must be numbers.")

    pass_streak = 0
    fail_streak = 0
    for outcome in outcomes:
        if outcome:
            pass_streak += 1
            fail_streak = 0
        else:
            fail_streak += 1
            pass_streak = 0

    reasons: List[str] = []
    error_rate = payload.get("error_rate")
    error_samples = payload.get("error_samples", 0)
    threshold = _float_field(
        payload, "error_rate_threshold", DEFAULT_ERROR_RATE_THRESHOLD, 0.0, 1.0
    )
    if threshold is None:
        return _invalid("error_rate_threshold must be a number.")
    if (
        isinstance(error_rate, (int, float))
        and not isinstance(error_rate, bool)
        and isinstance(error_samples, int)
        and not isinstance(error_samples, bool)
        and error_samples >= DEFAULT_ERROR_MIN_SAMPLES
        and float(error_rate) > threshold
    ):
        reasons.append(
            f"error_rate {float(error_rate):.3f} over {error_samples} "
            f"samples breaches threshold {threshold:.3f}"
        )
    if fail_streak >= max_fail_streak:
        reasons.append(
            f"{fail_streak} consecutive readiness failures "
            f"(limit {max_fail_streak})"
        )

    if reasons:
        verdict = "rollback_recommended"
    elif pass_streak >= required:
        verdict = "proceed"
    elif elapsed_s >= timeout_s:
        verdict = "rollback_recommended"
        reasons.append(
            f"readiness gate timed out after {elapsed_s:g}s without "
            f"{required} consecutive passes"
        )
    else:
        verdict = "wait"

    result = {
        "verdict": verdict,
        "service": service,
        "rollback_target": str(payload.get("current_version") or "").strip() or None,
        "checks_seen": len(outcomes),
        "pass_streak": pass_streak,
        "fail_streak": fail_streak,
        "readiness_required": required,
        "elapsed_s": elapsed_s,
        "readiness_timeout_s": timeout_s,
        "reasons": reasons,
        "note": (
            "Recommendation only: the caller gates traffic shifts "
            "and rollbacks on this verdict."
        ),
    }
    _record("evaluate", result, time.time() if now is None else now)
    return result


def status() -> Dict[str, Any]:
    return {
        "strategies": list(STRATEGIES),
        "max_replicas": MAX_REPLICAS,
        "default_readiness_required": DEFAULT_READINESS_REQUIRED,
        "default_readiness_timeout_s": DEFAULT_READINESS_TIMEOUT_S,
        "default_rollback_window_s": DEFAULT_ROLLBACK_WINDOW_S,
        "history_entries": len(_history),
        "executes_nothing_itself": True,
    }


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _disabled() -> Any:
    from aiohttp import web

    return web.json_response({"error": "transporter-deploy disabled"}, status=404)


async def transporter_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(status())


async def transporter_plan(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = plan(body)
    code = 400 if result["verdict"] == "invalid" else 200
    return web.json_response(result, status=code)


async def transporter_evaluate(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = evaluate(body)
    if result["verdict"] == "invalid":
        code = 400
    elif result["verdict"] == "rollback_recommended":
        code = 422
    else:
        code = 200
    return web.json_response(result, status=code)
