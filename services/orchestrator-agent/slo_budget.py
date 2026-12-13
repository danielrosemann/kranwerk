"""SLO / error-budget tracker (ideas #22 + #99).

#22 (``retroactive-sla-negotiator``) and #99 (``kessel-run-slo-
optimizer``) share one honest core: document SLO violations and
error-budget consumption so SLA reviews and optimisation decisions
rest on recorded numbers, not on redefined results after an outage.
Nothing in the orchestrator tracks an SLO today — health checks,
alerts and incidents exist, but no budget arithmetic connects them.

Model: register an SLO per service (target availability percent,
rolling window). Feed outcome events (success/failure, optional
latency_ms). The tracker computes, over the window:

- observed availability and total/failed event counts,
- error budget: allowed failures, consumed, remaining (percent),
- burn rate: consumption speed relative to the window; >1 means the
  budget runs out before the window ends, with a projected
  exhaustion timestamp,
- a verdict: ``healthy`` / ``at-risk`` (burn > 1 or >75% consumed) /
  ``exhausted`` (budget gone — recommends a deploy freeze, tying
  into the existing deploy-freeze mechanism, never enforcing it),
- latency trend (first-half vs second-half mean) with a concrete,
  checkable suggestion when it degrades materially (#99's advisor,
  kept honest: suggestions name the observed numbers).

Events are append-only with secret-free payloads (only the fields
above are stored), capped per service, JSON-persisted. Advisory
only: no freeze is applied, no deploy blocked.
"""

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("SLO_BUDGET_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv("SLO_BUDGET_STORE", "slo_budget.json")
EVENT_LIMIT = 20000


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("slo_budget", default=False)
    except Exception:
        return False


class SloBudgetTracker:
    def __init__(self, store_path: Optional[str] = None) -> None:
        self._store_path = store_path or STORE_PATH
        self._slos: Dict[str, Dict[str, Any]] = {}
        self._events: Dict[str, List[Dict[str, Any]]] = {}
        self._load()

    def _load(self) -> None:
        try:
            with open(self._store_path, encoding="utf-8") as fh:
                data = json.load(fh)
            self._slos = data.get("slos", {})
            self._events = data.get("events", {})
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        tmp = self._store_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"slos": self._slos, "events": self._events}, fh)
            os.replace(tmp, self._store_path)
        except OSError:
            logger.warning("slo_budget: could not persist store", exc_info=True)

    def register(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        service = str(payload.get("service") or "")
        try:
            target = float(payload.get("target_percent"))
            window = int(payload.get("window_seconds", 30 * 24 * 3600))
        except (TypeError, ValueError):
            return {"verdict": "invalid", "reason": "target_percent must be a number."}
        if not service or not (0 < target < 100) or window <= 0:
            return {
                "verdict": "invalid",
                "reason": "Needs service, 0 < target_percent < 100, window > 0.",
            }
        self._slos[service] = {"target_percent": target, "window_seconds": window}
        self._events.setdefault(service, [])
        self._save()
        return {"verdict": "ok", "service": service, **self._slos[service]}

    def record(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        service = str(payload.get("service") or "")
        if service not in self._slos:
            return {
                "verdict": "invalid",
                "reason": f"No SLO registered for {service!r}.",
            }
        success = payload.get("success")
        if not isinstance(success, bool):
            return {"verdict": "invalid", "reason": "success must be a boolean."}
        now = time.time() if now is None else now
        event: Dict[str, Any] = {"at": now, "success": success}
        latency = payload.get("latency_ms")
        if isinstance(latency, (int, float)) and latency >= 0:
            event["latency_ms"] = float(latency)
        events = self._events.setdefault(service, [])
        events.append(event)
        del events[:-EVENT_LIMIT]
        self._save()
        return self.report(service, now=now)

    def report(self, service: str, now: Optional[float] = None) -> Dict[str, Any]:
        slo = self._slos.get(service)
        if slo is None:
            return {
                "verdict": "invalid",
                "reason": f"No SLO registered for {service!r}.",
            }
        now = time.time() if now is None else now
        window = slo["window_seconds"]
        events = [e for e in self._events.get(service, []) if now - e["at"] <= window]
        total = len(events)
        failed = sum(1 for e in events if not e["success"])
        allowed_ratio = 1 - slo["target_percent"] / 100.0
        allowed_failures = allowed_ratio * total
        consumed_ratio = (failed / allowed_failures) if allowed_failures else 0.0
        availability = (100.0 * (total - failed) / total) if total else None

        burn_rate = None
        projected_exhaustion = None
        if total and events:
            span = max(now - min(e["at"] for e in events), 1.0)
            window_fraction = min(span / window, 1.0)
            if window_fraction > 0:
                burn_rate = consumed_ratio / window_fraction
            if burn_rate and burn_rate > 1 and consumed_ratio < 1:
                remaining_fraction = (1 - consumed_ratio) / burn_rate
                projected_exhaustion = now + remaining_fraction * window

        if total == 0:
            verdict, action = "unknown", "observe"
            reason = "No events in the window yet; not guessing."
        elif consumed_ratio >= 1:
            verdict, action = "exhausted", "recommend-deploy-freeze"
            reason = (
                f"Error budget exhausted ({failed} failures, "
                f"{allowed_failures:.1f} allowed at {slo['target_percent']}% "
                f"over {total} events). Recommending a deploy freeze; "
                "not enforcing one."
            )
        elif consumed_ratio >= 0.75 or (burn_rate or 0) > 1:
            verdict, action = "at-risk", "warn-operator"
            reason = f"{consumed_ratio:.0%} of the error budget consumed" + (
                f", burn rate {burn_rate:.2f}x." if burn_rate else "."
            )
        else:
            verdict, action = "healthy", "none"
            reason = f"{consumed_ratio:.0%} of the error budget consumed."

        suggestion = self._latency_suggestion(events)
        return {
            "service": service,
            "target_percent": slo["target_percent"],
            "window_seconds": window,
            "events_total": total,
            "events_failed": failed,
            "availability_percent": availability,
            "allowed_failures": allowed_failures,
            "budget_consumed_ratio": consumed_ratio,
            "budget_remaining_ratio": max(0.0, 1 - consumed_ratio),
            "burn_rate": burn_rate,
            "projected_exhaustion_at": projected_exhaustion,
            "verdict": verdict,
            "recommended_action": action,
            "reason": reason,
            "suggestion": suggestion,
        }

    @staticmethod
    def _latency_suggestion(events: List[Dict[str, Any]]) -> Optional[str]:
        lat = [e["latency_ms"] for e in events if "latency_ms" in e]
        if len(lat) < 10:
            return None
        half = len(lat) // 2
        first = sum(lat[:half]) / half
        second = sum(lat[half:]) / (len(lat) - half)
        if first > 0 and second > first * 1.5:
            return (
                f"Mean latency rose from {first:.0f}ms to {second:.0f}ms "
                f"(+{(second / first - 1):.0%}) across the window; check "
                "recent deployments/config changes in the event recorder "
                "before tuning anything."
            )
        return None

    def status(self, now: Optional[float] = None) -> Dict[str, Any]:
        return {
            "services": {
                service: self.report(service, now=now) for service in sorted(self._slos)
            }
        }


tracker = SloBudgetTracker()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def slo_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "slo-budget disabled"}, status=404)
    return web.json_response(tracker.status())


async def slo_register(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "slo-budget disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = tracker.register(body)
    return web.json_response(
        result, status=400 if result["verdict"] == "invalid" else 201
    )


async def slo_record(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "slo-budget disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = tracker.record(body)
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] in ("exhausted", "at-risk"):
        status = 422
    else:
        status = 200
    return web.json_response(result, status=status)


async def slo_report(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "slo-budget disabled"}, status=404)
    service = request.match_info.get("service", "")
    result = tracker.report(service)
    return web.json_response(
        result, status=404 if result["verdict"] == "invalid" else 200
    )
