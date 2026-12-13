"""Postmortem time machine (idea #12, ``postmortem-time-machine``).

Incidents already carry their own timeline (``incidents.py``, idea
#81), but that timeline only starts when a human opens the incident.
Everything that actually caused the outage — the deployment twenty
minutes earlier, the config change, the metric creeping up — happened
before anyone knew there would be a postmortem, and nothing records
it in one place. Each campaign module keeps its own audit history;
none of them can answer "what changed around this service before
14:03?".

This recorder is that missing layer: producers append small,
timestamped events (deployment, config change, metric, health,
alert, note), and a postmortem query correlates them around an
incident time:

* the reproducible timeline for a window, deterministically ordered
  (timestamp, then insertion sequence — re-running the query yields
  the same timeline),
* the state just before the incident: the latest event of each kind
  at or before that moment ("jump back to before the outage"),
* candidate changes: deployments and config changes inside the
  look-back window, closest to the incident first. Candidates, not
  culprits — correlation is labelled as such, never as causation.

Safety bounds, same spirit as the rest of the campaign: metadata
values under secret-looking keys are redacted before storage (key
names only, never values), the store is capped with oldest-first
pruning, and an optional ``dedupe_key`` makes producer retries
idempotent instead of double-recording. Events persist in a JSON
file with atomic replace (the ``incidents.py`` pattern) because a
recorder that forgets on restart is useless for postmortems.
Advisory only: it records and correlates, it never acts.
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("EVENT_RECORDER_ENABLED", "false").lower() == "true"

KINDS = {
    "deployment",
    "config_change",
    "metric",
    "health",
    "alert",
    "incident",
    "note",
}
# Kinds that change the system; these are the postmortem candidates.
CHANGE_KINDS = {"deployment", "config_change"}
_SECRET_MARKERS = ("secret", "password", "passwd", "token", "api_key", "apikey")
MAX_EVENTS = 5000
DEFAULT_WINDOW_S = 3600


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("event_recorder", default=False)
    except Exception:
        return False


def _parse_at(value: Any, now: float) -> Optional[float]:
    """Epoch seconds from a number or ISO-8601 string; None if invalid."""
    if value is None:
        return now
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def _redact(metadata: Any) -> Dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    clean: Dict[str, Any] = {}
    for key, value in metadata.items():
        name = str(key)
        lowered = name.lower()
        if any(marker in lowered for marker in _SECRET_MARKERS) or lowered.endswith(
            "_key"
        ):
            clean[name] = "[redacted]"
        elif isinstance(value, (str, int, float, bool)) or value is None:
            clean[name] = value
        else:
            clean[name] = str(value)[:200]
    return clean


class EventRecorder:
    """Append-only event log with postmortem correlation queries."""

    def __init__(self, store_path: Optional[str] = None) -> None:
        self._store_path = store_path
        self._events: List[Dict[str, Any]] = self._load()
        self._seq = max((e.get("seq", 0) for e in self._events), default=0)

    # -- storage -----------------------------------------------------

    def _path(self) -> str:
        return self._store_path or os.getenv(
            "EVENT_RECORDER_STORE",
            os.path.join(os.path.dirname(__file__), "event_recorder.json"),
        )

    def _load(self) -> List[Dict[str, Any]]:
        try:
            with open(self._path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            events = data.get("events") if isinstance(data, dict) else None
            return events if isinstance(events, list) else []
        except (OSError, ValueError):
            return []

    def _save(self) -> None:
        path = self._path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"events": self._events}, fh)
        os.replace(tmp, path)

    # -- recording ---------------------------------------------------

    def record(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        service = str(payload.get("service") or "").strip()
        kind = str(payload.get("kind") or "").strip().lower()
        summary = str(payload.get("summary") or "").strip()
        if not service or kind not in KINDS or not summary:
            return {
                "verdict": "invalid",
                "reason": (
                    "Needs service, summary and a known kind " f"({sorted(KINDS)})."
                ),
            }
        now = time.time() if now is None else now
        at = _parse_at(payload.get("at"), now)
        if at is None:
            return {
                "verdict": "invalid",
                "reason": "at must be epoch seconds or ISO-8601.",
            }
        dedupe_key = str(payload.get("dedupe_key") or "").strip()
        if dedupe_key:
            for existing in self._events:
                if existing.get("dedupe_key") == dedupe_key:
                    return {
                        "verdict": "duplicate",
                        "event": existing,
                        "reason": "dedupe_key already recorded; not stored twice.",
                    }
        self._seq += 1
        event = {
            "seq": self._seq,
            "at": at,
            "recorded_at": now,
            "service": service,
            "kind": kind,
            "summary": summary[:500],
            "metadata": _redact(payload.get("metadata")),
        }
        if dedupe_key:
            event["dedupe_key"] = dedupe_key
        self._events.append(event)
        if len(self._events) > MAX_EVENTS:
            self._events = self._events[-MAX_EVENTS:]
        self._save()
        return {"verdict": "ok", "event": event}

    # -- queries -----------------------------------------------------

    def _ordered(self, service: str = "") -> List[Dict[str, Any]]:
        events = [e for e in self._events if not service or e["service"] == service]
        return sorted(events, key=lambda e: (e["at"], e["seq"]))

    def timeline(
        self,
        service: str = "",
        since: Optional[float] = None,
        until: Optional[float] = None,
        kind: str = "",
    ) -> List[Dict[str, Any]]:
        return [
            e
            for e in self._ordered(service)
            if (since is None or e["at"] >= since)
            and (until is None or e["at"] <= until)
            and (not kind or e["kind"] == kind)
        ]

    def postmortem(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        """Correlate events around an incident moment."""
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        service = str(payload.get("service") or "").strip()
        now = time.time() if now is None else now
        at = _parse_at(payload.get("at"), now)
        if at is None:
            return {
                "verdict": "invalid",
                "reason": "at must be epoch seconds or ISO-8601.",
            }
        try:
            window = float(payload.get("window_s", DEFAULT_WINDOW_S))
            after = float(payload.get("after_s", window))
        except (TypeError, ValueError):
            return {"verdict": "invalid", "reason": "window_s must be a number."}
        window = min(max(window, 0.0), 7 * 86400.0)
        after = min(max(after, 0.0), 7 * 86400.0)

        events = self._ordered(service)
        timeline = [e for e in events if at - window <= e["at"] <= at + after]
        # State just before the incident: latest event per kind.
        state_before: Dict[str, Any] = {}
        for event in events:
            if event["at"] <= at:
                state_before[event["kind"]] = event
        candidates = [
            {**e, "seconds_before_incident": round(at - e["at"], 3)}
            for e in reversed(timeline)
            if e["kind"] in CHANGE_KINDS and e["at"] <= at
        ]
        counts: Dict[str, int] = {}
        for event in timeline:
            counts[event["kind"]] = counts.get(event["kind"], 0) + 1
        return {
            "verdict": "ok",
            "service": service or None,
            "incident_at": at,
            "window_s": window,
            "after_s": after,
            "timeline": timeline,
            "counts_by_kind": counts,
            "state_before": state_before,
            "candidate_changes": candidates,
            "note": (
                "Candidate changes are correlations in the look-back "
                "window, closest first — not proven causes."
            ),
        }

    def status(self) -> Dict[str, Any]:
        services = sorted({e["service"] for e in self._events})
        return {
            "kinds": sorted(KINDS),
            "change_kinds": sorted(CHANGE_KINDS),
            "events": len(self._events),
            "max_events": MAX_EVENTS,
            "services": services,
        }


recorder = EventRecorder()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _disabled() -> Any:
    from aiohttp import web

    return web.json_response({"error": "event-recorder disabled"}, status=404)


async def event_recorder_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(recorder.status())


async def event_recorder_record(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = recorder.record(body)
    status = 201 if result["verdict"] == "ok" else 200
    if result["verdict"] == "invalid":
        status = 400
    return web.json_response(result, status=status)


async def event_recorder_timeline(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    query = request.query
    since = _parse_at(query.get("since"), 0.0) if query.get("since") else None
    until = _parse_at(query.get("until"), 0.0) if query.get("until") else None
    if (query.get("since") and since is None) or (query.get("until") and until is None):
        return web.json_response(
            {"error": "since/until must be epoch seconds or ISO-8601"},
            status=400,
        )
    events = recorder.timeline(
        service=query.get("service", ""),
        since=since,
        until=until,
        kind=query.get("kind", "").lower(),
    )
    return web.json_response({"events": events, "count": len(events)})


async def event_recorder_postmortem(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = recorder.postmortem(body)
    status = 200 if result["verdict"] == "ok" else 400
    return web.json_response(result, status=status)
