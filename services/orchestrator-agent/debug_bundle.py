"""Swamp debugger (idea #98, ``dagobah-swamp-debugger``).

Debugging a sick service means wading through four separate swamps:
log lines in the panel, events in the recorder (#12), a config that
may or may not have changed, and metric samples somewhere else. The
panel doctor checks the host right now (memory, CPU, disk) and the
event recorder correlates its own events around an incident, but
nothing merges the signals of one service into a single chronological
diagnostic bundle that a human can read top to bottom.

This module is that merge. The caller supplies the raw material for
one service — log lines, events, metric samples, and optionally the
config before/after — and gets back:

* one timeline, deterministically ordered (timestamp, then source
  order), with secrets redacted from log text and config values,
* the first error in the window and error signatures (messages with
  numbers/ids normalised away) grouped by count, so "the same crash
  400 times" reads as one line instead of 400,
* per-metric min/max/last, config changes (added/removed/changed
  keys, secret values never shown), and silence gaps in the timeline
  longer than a threshold — a service that stopped saying anything is
  itself a finding.

Honest limit: it collects nothing itself. Gathering logs/metrics from
Docker or the panel and feeding them in is the follow-up wiring, the
same split as the load-test (#37) and flaky-test (#60) registries.
Advisory only: it bundles and summarises, it never acts, and ordering
in the timeline is correlation, not proven causation.
"""

import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("DEBUG_BUNDLE_ENABLED", "false").lower() == "true"

MAX_ITEMS = 500
MAX_MESSAGE = 500
ERROR_LEVELS = {"error", "fatal", "critical"}
DEFAULT_GAP_S = 300.0
_SECRET_MARKERS = ("secret", "password", "passwd", "token", "api_key", "apikey")
# key=value / key: value secrets, bearer tokens, URL credentials.
_REDACT_PATTERNS = (
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b(\s*[:=]\s*)\S+"),
    re.compile(r"(?i)\bBearer\s+\S+"),
    re.compile(r"(://[^:/@\s]+:)[^@/\s]+(@)"),
)
_SIGNATURE_NOISE = (
    re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}"),  # uuid-ish
    re.compile(r"\b[0-9a-fA-F]{12,}\b"),  # long hex ids
    re.compile(r"\d+(?:\.\d+)?"),  # numbers
)


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("debug_bundle", default=False)
    except Exception:
        return False


def _parse_at(value: Any) -> Optional[float]:
    """Epoch seconds from a number or ISO-8601 string; None if invalid."""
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


def _redact_text(text: str) -> str:
    for pattern in _REDACT_PATTERNS:
        text = pattern.sub(
            lambda m: (
                m.group(1) + m.group(2) + "[redacted]"
                if m.lastindex and m.lastindex >= 2
                else "[redacted]"
            ),
            text,
        )
    return text


def _is_secret_key(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in _SECRET_MARKERS) or lowered.endswith(
        "_key"
    )


def _signature(message: str) -> str:
    sig = message
    for pattern in _SIGNATURE_NOISE:
        sig = pattern.sub("#", sig)
    return " ".join(sig.split())[:200]


def _config_changes(before: Any, after: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None

    def shown(name: str, value: Any) -> Any:
        if _is_secret_key(name):
            return "[redacted]"
        return value if isinstance(value, (str, int, float, bool)) else str(value)[:200]

    changed = {}
    for name in sorted(set(before) & set(after)):
        if before[name] != after[name]:
            changed[name] = {
                "before": shown(name, before[name]),
                "after": shown(name, after[name]),
            }
    return {
        "added": {k: shown(k, after[k]) for k in sorted(set(after) - set(before))},
        "removed": sorted(set(before) - set(after)),
        "changed": changed,
    }


def build_bundle(payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Merge one service's signals into a diagnostic bundle."""
    if not isinstance(payload, dict):
        return {"verdict": "invalid", "reason": "Body must be an object."}
    service = str(payload.get("service") or "").strip()
    if not service:
        return {"verdict": "invalid", "reason": "Needs a service name."}
    try:
        gap_s = float(payload.get("gap_threshold_s", DEFAULT_GAP_S))
    except (TypeError, ValueError):
        return {"verdict": "invalid", "reason": "gap_threshold_s must be a number."}
    gap_s = min(max(gap_s, 0.0), 7 * 86400.0)
    now = time.time() if now is None else now

    timeline: List[Dict[str, Any]] = []
    skipped: Dict[str, int] = {}
    seq = 0

    def add(source: str, at: float, text: str, level: str = "") -> None:
        nonlocal seq
        seq += 1
        entry = {
            "at": at,
            "seq": seq,
            "source": source,
            "text": _redact_text(text[:MAX_MESSAGE]),
        }
        if level:
            entry["level"] = level
        timeline.append(entry)

    sections = {}
    for name in ("logs", "events", "metrics"):
        raw = payload.get(name) or []
        if not isinstance(raw, list):
            return {"verdict": "invalid", "reason": f"{name} must be a list."}
        sections[name] = raw[:MAX_ITEMS]
        if len(raw) > MAX_ITEMS:
            skipped[name + "_over_limit"] = len(raw) - MAX_ITEMS

    for item in sections["logs"]:
        if not isinstance(item, dict):
            skipped["logs"] = skipped.get("logs", 0) + 1
            continue
        at = _parse_at(item.get("at"))
        message = str(item.get("message") or "").strip()
        if at is None or not message:
            skipped["logs"] = skipped.get("logs", 0) + 1
            continue
        level = str(item.get("level") or "info").strip().lower()
        add("log", at, message, level)

    for item in sections["events"]:
        if not isinstance(item, dict):
            skipped["events"] = skipped.get("events", 0) + 1
            continue
        at = _parse_at(item.get("at"))
        summary = str(item.get("summary") or "").strip()
        if at is None or not summary:
            skipped["events"] = skipped.get("events", 0) + 1
            continue
        kind = str(item.get("kind") or "note").strip().lower()
        add("event", at, summary, kind)

    metric_stats: Dict[str, Dict[str, Any]] = {}
    for item in sections["metrics"]:
        if not isinstance(item, dict):
            skipped["metrics"] = skipped.get("metrics", 0) + 1
            continue
        at = _parse_at(item.get("at"))
        name = str(item.get("name") or "").strip()
        value = item.get("value")
        if (
            at is None
            or not name
            or not isinstance(value, (int, float))
            or isinstance(value, bool)
        ):
            skipped["metrics"] = skipped.get("metrics", 0) + 1
            continue
        add("metric", at, f"{name}={value}")
        stats = metric_stats.setdefault(
            name,
            {"samples": 0, "min": value, "max": value, "last": value, "last_at": at},
        )
        stats["samples"] += 1
        stats["min"] = min(stats["min"], value)
        stats["max"] = max(stats["max"], value)
        if at >= stats["last_at"]:
            stats["last"] = value
            stats["last_at"] = at

    timeline.sort(key=lambda e: (e["at"], e["seq"]))

    counts: Dict[str, int] = {}
    errors: List[Dict[str, Any]] = []
    signatures: Dict[str, Dict[str, Any]] = {}
    for entry in timeline:
        counts[entry["source"]] = counts.get(entry["source"], 0) + 1
        is_error = entry.get("level") in ERROR_LEVELS or (
            entry["source"] == "event" and entry.get("level") == "alert"
        )
        if is_error:
            errors.append(entry)
            sig = _signature(entry["text"])
            group = signatures.setdefault(
                sig, {"signature": sig, "count": 0, "first_at": entry["at"]}
            )
            group["count"] += 1
            group["last_at"] = entry["at"]

    gaps = []
    for prev, cur in zip(timeline, timeline[1:]):
        silence = cur["at"] - prev["at"]
        if gap_s and silence > gap_s:
            gaps.append(
                {
                    "from_at": prev["at"],
                    "to_at": cur["at"],
                    "silence_s": round(silence, 3),
                }
            )

    return {
        "verdict": "errors_found" if errors else "clean",
        "service": service,
        "built_at": now,
        "counts_by_source": counts,
        "skipped": skipped,
        "first_error": errors[0] if errors else None,
        "error_signatures": sorted(
            signatures.values(), key=lambda g: (-g["count"], g["first_at"])
        ),
        "metrics": metric_stats,
        "config_changes": _config_changes(
            payload.get("config_before"), payload.get("config_after")
        ),
        "gaps": gaps[:20],
        "timeline": timeline,
        "note": (
            "Timeline order is correlation across sources, " "not proven causation."
        ),
    }


def status() -> Dict[str, Any]:
    return {
        "max_items_per_source": MAX_ITEMS,
        "error_levels": sorted(ERROR_LEVELS),
        "default_gap_threshold_s": DEFAULT_GAP_S,
        "collects_nothing_itself": True,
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

    return web.json_response({"error": "debug-bundle disabled"}, status=404)


async def debug_bundle_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(status())


async def debug_bundle_build(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = build_bundle(body)
    code = 400 if result["verdict"] == "invalid" else 200
    return web.json_response(result, status=code)
