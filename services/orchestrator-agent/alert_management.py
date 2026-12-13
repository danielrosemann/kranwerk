"""Alert management (idea #46, ``possessed-prometheus-alerts``).

The panel already has alert configs (``alert_configs`` CRUD) and an
alert history with acknowledge — but nothing anywhere evaluates a
rule or writes a history row, so the history can only ever be empty.
The configs are also stored unvalidated (any metric/operator/
threshold goes in, PATCH forwards the request body wholesale), and
the orchestrator's ``ALERT_THRESHOLDS`` in ``config.py`` is imported
nowhere. Alerts are configured, never managed.

This module is the missing management layer, following the campaign
pattern (JSON store, feature flag, default off, advisory only):

* validated rules — metric, operator, numeric threshold, severity,
  optional service scope, ``consecutive_samples`` before firing and
  a ``cooldown_s`` dedupe window; unknown fields are rejected
  instead of mass-assigned,
* versioned changes — every update bumps ``version`` and appends a
  diff (field, old, new) to the rule's capped history,
* rule testing — dry-run a stored or unsaved rule against sample
  values and see whether/when it would fire, without recording
  anything,
* evaluation with grouping — metric samples are checked against
  matching enabled rules; a firing rule opens one alert per
  (rule, service) group, repeats while it stays firing only bump
  ``count``/``last_seen_at`` (duplicates suppressed, and counted as
  such), and a sample back in range resolves the alert,
* noise detection — per-rule fire/flap/duplicate statistics over a
  window, flagging rules that fire constantly, flap between firing
  and resolved, or mostly produce suppressed duplicates.

It never notifies anyone itself: firing produces alert records a
notifier (panel history, event webhooks #36) can consume; wiring
that delivery is a separate, explicit step.
"""

import json
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

ENABLED = os.getenv("ALERT_MANAGEMENT_ENABLED", "false").lower() == "true"

OPERATORS = {">", ">=", "<", "<=", "==", "!="}
SEVERITIES = {"info", "warning", "critical"}
RULE_FIELDS = {
    "name",
    "metric",
    "operator",
    "threshold",
    "severity",
    "service",
    "enabled",
    "consecutive_samples",
    "cooldown_s",
}
MAX_RULES = 500
MAX_ALERTS = 2000
MAX_HISTORY = 20
DEFAULT_COOLDOWN_S = 900
# Noise verdict thresholds (per window, default 24 h).
NOISE_FIRES = 10
NOISE_FLAPS = 5
NOISE_DUPLICATE_RATIO = 0.8


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("alert_management", default=False)
    except Exception:
        return False


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _compare(value: float, operator: str, threshold: float) -> bool:
    if operator == ">":
        return value > threshold
    if operator == ">=":
        return value >= threshold
    if operator == "<":
        return value < threshold
    if operator == "<=":
        return value <= threshold
    if operator == "==":
        return value == threshold
    return value != threshold


def _validate_rule(
    payload: Any, base: Optional[Dict[str, Any]] = None
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Merge ``payload`` over ``base`` (for updates) and validate.

    Returns (fields, "") or (None, reason). Unknown fields are an
    error, not silently stored.
    """
    if not isinstance(payload, dict):
        return None, "Body must be an object."
    unknown = sorted(set(payload) - RULE_FIELDS)
    if unknown:
        return None, f"Unknown field(s): {', '.join(unknown)}."
    merged = dict(base or {})
    merged.update(payload)

    name = str(merged.get("name") or "").strip()
    metric = str(merged.get("metric") or "").strip()
    operator = str(merged.get("operator") or "").strip()
    threshold = merged.get("threshold")
    severity = str(merged.get("severity") or "warning").strip().lower()
    service = str(merged.get("service") or "").strip()
    enabled = merged.get("enabled", True)
    consecutive = merged.get("consecutive_samples", 1)
    cooldown = merged.get("cooldown_s", DEFAULT_COOLDOWN_S)
    if not name or not metric:
        return None, "Needs name and metric."
    if operator not in OPERATORS:
        return None, f"operator must be one of {sorted(OPERATORS)}."
    if not _is_number(threshold):
        return None, "threshold must be a number."
    if severity not in SEVERITIES:
        return None, f"severity must be one of {sorted(SEVERITIES)}."
    if not isinstance(enabled, bool):
        return None, "enabled must be a boolean."
    if not isinstance(consecutive, int) or isinstance(consecutive, bool):
        return None, "consecutive_samples must be an integer."
    if not 1 <= consecutive <= 100:
        return None, "consecutive_samples must be between 1 and 100."
    if not _is_number(cooldown) or not 0 <= float(cooldown) <= 7 * 86400:
        return None, "cooldown_s must be between 0 and 604800."
    return (
        {
            "name": name[:120],
            "metric": metric[:120],
            "operator": operator,
            "threshold": float(threshold),
            "severity": severity,
            "service": service[:120],
            "enabled": enabled,
            "consecutive_samples": consecutive,
            "cooldown_s": float(cooldown),
        },
        "",
    )


class AlertManager:
    """Validated, versioned alert rules with grouped evaluation."""

    def __init__(self, store_path: Optional[str] = None) -> None:
        self._store_path = store_path
        data = self._load()
        self._rules: List[Dict[str, Any]] = data.get("rules", [])
        self._alerts: List[Dict[str, Any]] = data.get("alerts", [])
        # (rule_id, service) -> current breach streak. Runtime state
        # only; a restart resets streaks, never recorded alerts.
        self._streaks: Dict[Tuple[str, str], int] = {}

    # -- storage -----------------------------------------------------

    def _path(self) -> str:
        return self._store_path or os.getenv(
            "ALERT_MANAGEMENT_STORE",
            os.path.join(os.path.dirname(__file__), "alert_management.json"),
        )

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self._path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return {
                    "rules": (
                        data.get("rules") if isinstance(data.get("rules"), list) else []
                    ),
                    "alerts": (
                        data.get("alerts")
                        if isinstance(data.get("alerts"), list)
                        else []
                    ),
                }
        except (OSError, ValueError):
            pass
        return {"rules": [], "alerts": []}

    def _save(self) -> None:
        path = self._path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"rules": self._rules, "alerts": self._alerts}, fh)
        os.replace(tmp, path)

    # -- rules ---------------------------------------------------------

    def _find_rule(self, rule_id: str) -> Optional[Dict[str, Any]]:
        for rule in self._rules:
            if rule["id"] == rule_id:
                return rule
        return None

    def create_rule(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        fields, reason = _validate_rule(payload)
        if fields is None:
            return {"verdict": "invalid", "reason": reason}
        if len(self._rules) >= MAX_RULES:
            return {"verdict": "invalid", "reason": f"Rule cap ({MAX_RULES}) reached."}
        now = time.time() if now is None else now
        rule = {
            "id": uuid.uuid4().hex[:12],
            **fields,
            "version": 1,
            "created_at": now,
            "updated_at": now,
            "history": [{"version": 1, "at": now, "changes": {"created": True}}],
        }
        self._rules.append(rule)
        self._save()
        return {"verdict": "ok", "rule": rule}

    def update_rule(
        self, rule_id: str, payload: Any, now: Optional[float] = None
    ) -> Dict[str, Any]:
        rule = self._find_rule(rule_id)
        if rule is None:
            return {"verdict": "not_found", "reason": "No such rule."}
        fields, reason = _validate_rule(payload, base=rule)
        if fields is None:
            return {"verdict": "invalid", "reason": reason}
        changes = {
            key: {"old": rule[key], "new": value}
            for key, value in fields.items()
            if rule[key] != value
        }
        if not changes:
            return {"verdict": "unchanged", "rule": rule}
        now = time.time() if now is None else now
        rule.update(fields)
        rule["version"] += 1
        rule["updated_at"] = now
        rule["history"] = (
            rule["history"]
            + [{"version": rule["version"], "at": now, "changes": changes}]
        )[-MAX_HISTORY:]
        self._save()
        return {"verdict": "ok", "rule": rule}

    def delete_rule(self, rule_id: str) -> Dict[str, Any]:
        rule = self._find_rule(rule_id)
        if rule is None:
            return {"verdict": "not_found", "reason": "No such rule."}
        self._rules = [r for r in self._rules if r["id"] != rule_id]
        self._save()
        return {"verdict": "ok", "deleted": rule_id}

    def list_rules(self) -> List[Dict[str, Any]]:
        return list(self._rules)

    # -- testing (dry run, records nothing) ----------------------------

    def test_rule(self, payload: Any) -> Dict[str, Any]:
        """Would this rule fire on these samples? Pure dry run."""
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        if payload.get("rule_id"):
            rule = self._find_rule(str(payload["rule_id"]))
            if rule is None:
                return {"verdict": "not_found", "reason": "No such rule."}
            fields = {key: rule[key] for key in RULE_FIELDS}
        else:
            fields, reason = _validate_rule(payload.get("rule"))
            if fields is None:
                return {"verdict": "invalid", "reason": reason}
        samples = payload.get("samples")
        if samples is None and _is_number(payload.get("value")):
            samples = [{"value": payload["value"]}]
        if not isinstance(samples, list) or not samples:
            return {
                "verdict": "invalid",
                "reason": "Needs samples: [{value, at?}, ...] or a single value.",
            }
        streak = 0
        first_fire_at: Optional[float] = None
        fires = 0
        for index, sample in enumerate(samples):
            if not isinstance(sample, dict) or not _is_number(sample.get("value")):
                return {
                    "verdict": "invalid",
                    "reason": "Each sample needs a numeric value.",
                }
            if _compare(
                float(sample["value"]), fields["operator"], fields["threshold"]
            ):
                streak += 1
                if streak == fields["consecutive_samples"]:
                    fires += 1
                    if first_fire_at is None:
                        at = sample.get("at")
                        first_fire_at = float(at) if _is_number(at) else float(index)
            else:
                streak = 0
        return {
            "verdict": "ok",
            "would_fire": fires > 0,
            "fires": fires,
            "first_fire_at": first_fire_at,
            "samples": len(samples),
            "rule": fields,
            "note": "Dry run: nothing was recorded or notified.",
        }

    # -- evaluation ------------------------------------------------------

    def _open_alert(self, rule_id: str, service: str) -> Optional[Dict[str, Any]]:
        for alert in self._alerts:
            if (
                alert["rule_id"] == rule_id
                and alert["service"] == service
                and alert["state"] == "firing"
            ):
                return alert
        return None

    def evaluate(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        """Check one metric sample against matching enabled rules."""
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        service = str(payload.get("service") or "").strip()
        metric = str(payload.get("metric") or "").strip()
        value = payload.get("value")
        if not service or not metric or not _is_number(value):
            return {
                "verdict": "invalid",
                "reason": "Needs service, metric and a numeric value.",
            }
        now = time.time() if now is None else now
        at = payload.get("at")
        at = float(at) if _is_number(at) else now
        results = []
        changed = False
        for rule in self._rules:
            if not rule["enabled"] or rule["metric"] != metric:
                continue
            if rule["service"] and rule["service"] != service:
                continue
            key = (rule["id"], service)
            breached = _compare(float(value), rule["operator"], rule["threshold"])
            open_alert = self._open_alert(rule["id"], service)
            if breached:
                self._streaks[key] = self._streaks.get(key, 0) + 1
                if self._streaks[key] < rule["consecutive_samples"]:
                    results.append(
                        {
                            "rule_id": rule["id"],
                            "state": "pending",
                            "streak": self._streaks[key],
                        }
                    )
                elif open_alert is not None:
                    # Duplicate of an already-firing alert: group it,
                    # count it, never raise a second alert.
                    open_alert["count"] += 1
                    open_alert["duplicates_suppressed"] += 1
                    open_alert["last_seen_at"] = at
                    open_alert["last_value"] = float(value)
                    changed = True
                    results.append(
                        {
                            "rule_id": rule["id"],
                            "state": "firing",
                            "alert_id": open_alert["id"],
                            "duplicate": True,
                        }
                    )
                else:
                    recent = [
                        a
                        for a in self._alerts
                        if a["rule_id"] == rule["id"]
                        and a["service"] == service
                        and a["state"] == "resolved"
                        and at - a["resolved_at"] < rule["cooldown_s"]
                    ]
                    if recent:
                        results.append(
                            {
                                "rule_id": rule["id"],
                                "state": "cooldown",
                                "alert_id": recent[-1]["id"],
                            }
                        )
                    else:
                        alert = {
                            "id": uuid.uuid4().hex[:12],
                            "rule_id": rule["id"],
                            "rule_version": rule["version"],
                            "service": service,
                            "metric": metric,
                            "severity": rule["severity"],
                            "state": "firing",
                            "value": float(value),
                            "last_value": float(value),
                            "threshold": rule["threshold"],
                            "operator": rule["operator"],
                            "count": 1,
                            "duplicates_suppressed": 0,
                            "acknowledged": False,
                            "first_seen_at": at,
                            "last_seen_at": at,
                            "resolved_at": None,
                        }
                        self._alerts.append(alert)
                        if len(self._alerts) > MAX_ALERTS:
                            self._alerts = self._alerts[-MAX_ALERTS:]
                        changed = True
                        results.append(
                            {
                                "rule_id": rule["id"],
                                "state": "firing",
                                "alert_id": alert["id"],
                                "duplicate": False,
                            }
                        )
            else:
                self._streaks[key] = 0
                if open_alert is not None:
                    open_alert["state"] = "resolved"
                    open_alert["resolved_at"] = at
                    open_alert["duration_s"] = round(
                        at - open_alert["first_seen_at"], 3
                    )
                    changed = True
                    results.append(
                        {
                            "rule_id": rule["id"],
                            "state": "resolved",
                            "alert_id": open_alert["id"],
                        }
                    )
                else:
                    results.append({"rule_id": rule["id"], "state": "ok"})
        if changed:
            self._save()
        return {
            "verdict": "ok",
            "service": service,
            "metric": metric,
            "value": float(value),
            "results": results,
        }

    def list_alerts(self, state: str = "") -> List[Dict[str, Any]]:
        return [a for a in self._alerts if not state or a["state"] == state]

    def acknowledge(self, alert_id: str) -> Dict[str, Any]:
        for alert in self._alerts:
            if alert["id"] == alert_id:
                alert["acknowledged"] = True
                self._save()
                return {"verdict": "ok", "alert": alert}
        return {"verdict": "not_found", "reason": "No such alert."}

    # -- noise -----------------------------------------------------------

    def noise_report(
        self, window_s: float = 86400.0, now: Optional[float] = None
    ) -> Dict[str, Any]:
        """Per-rule noise statistics: who cries wolf, and how."""
        now = time.time() if now is None else now
        window_s = min(max(float(window_s), 60.0), 30 * 86400.0)
        since = now - window_s
        report = []
        for rule in self._rules:
            alerts = [
                a
                for a in self._alerts
                if a["rule_id"] == rule["id"] and a["first_seen_at"] >= since
            ]
            fires = len(alerts)
            resolved = sum(1 for a in alerts if a["state"] == "resolved")
            duplicates = sum(a["duplicates_suppressed"] for a in alerts)
            samples = sum(a["count"] for a in alerts)
            ratio = round(duplicates / samples, 3) if samples else 0.0
            reasons = []
            if fires >= NOISE_FIRES:
                reasons.append(f"{fires} fires in window (>= {NOISE_FIRES})")
            if resolved >= NOISE_FLAPS:
                reasons.append(f"{resolved} fire/resolve cycles (>= {NOISE_FLAPS})")
            if samples >= 10 and ratio >= NOISE_DUPLICATE_RATIO:
                reasons.append(f"{ratio:.0%} of samples were suppressed duplicates")
            report.append(
                {
                    "rule_id": rule["id"],
                    "name": rule["name"],
                    "fires": fires,
                    "resolved": resolved,
                    "duplicates_suppressed": duplicates,
                    "duplicate_ratio": ratio,
                    "noisy": bool(reasons),
                    "reasons": reasons,
                }
            )
        report.sort(key=lambda r: (r["noisy"], r["fires"]), reverse=True)
        return {"window_s": window_s, "rules": report}

    def status(self) -> Dict[str, Any]:
        return {
            "rules": len(self._rules),
            "enabled_rules": sum(1 for r in self._rules if r["enabled"]),
            "alerts": len(self._alerts),
            "firing": sum(1 for a in self._alerts if a["state"] == "firing"),
            "operators": sorted(OPERATORS),
            "severities": sorted(SEVERITIES),
        }


manager = AlertManager()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _disabled() -> Any:
    from aiohttp import web

    return web.json_response({"error": "alert-management disabled"}, status=404)


def _respond(result: Dict[str, Any], ok_status: int = 200) -> Any:
    from aiohttp import web

    status = ok_status
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] == "not_found":
        status = 404
    return web.json_response(result, status=status)


async def alert_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(manager.status())


async def alert_rule_list(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    rules = manager.list_rules()
    return web.json_response({"rules": rules, "count": len(rules)})


async def alert_rule_create(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        from aiohttp import web

        return web.json_response({"error": "invalid JSON body"}, status=400)
    return _respond(manager.create_rule(body), ok_status=201)


async def alert_rule_update(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        from aiohttp import web

        return web.json_response({"error": "invalid JSON body"}, status=400)
    return _respond(manager.update_rule(request.match_info["rule_id"], body))


async def alert_rule_delete(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    return _respond(manager.delete_rule(request.match_info["rule_id"]))


async def alert_rule_test(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        from aiohttp import web

        return web.json_response({"error": "invalid JSON body"}, status=400)
    return _respond(manager.test_rule(body))


async def alert_evaluate(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        from aiohttp import web

        return web.json_response({"error": "invalid JSON body"}, status=400)
    return _respond(manager.evaluate(body))


async def alert_list(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    alerts = manager.list_alerts(state=request.query.get("state", ""))
    return web.json_response({"alerts": alerts, "count": len(alerts)})


async def alert_acknowledge(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    return _respond(manager.acknowledge(request.match_info["alert_id"]))


async def alert_noise(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    try:
        window = float(request.query.get("window_s", 86400))
    except ValueError:
        return web.json_response({"error": "window_s must be a number"}, status=400)
    return web.json_response(manager.noise_report(window_s=window))
