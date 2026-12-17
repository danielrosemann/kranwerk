"""Mission Control for coding agents (campaign 2, item 2).

Coding agents run scattered: PC, VPS, laptop - with no overview
of who is farming what, who is AFK, who died in an error loop.
No multi-agent UI exists for that. This module is the registry
and judgement layer: agents (or a thin wrapper around Claude
Code / Cursor / Aider) heartbeat in with status, current task,
files touched, token usage and last log line; Mission Control
classifies each agent as coding / waiting / stuck / done / afk
and surfaces the ones needing a human (error loop, stuck, cost
spike) as an attention list.

Advisory split: it observes and recommends (kill + rollback is a
recommendation naming the agent, never executed here). The
wrapper that streams from each machine and the control UI are
the separate follow-ups; this is the contract they speak.
"""

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("MISSION_CONTROL_ENABLED", "false").lower() == "true"

MAX_AGENTS = 100
MAX_LOG_LINE = 500
STUCK_AFTER_S = 1200.0
AFK_AFTER_S = 1800.0
ERROR_LOOP_THRESHOLD = 3
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
STATUSES = ("coding", "waiting", "done", "error")

_agents: Dict[str, Dict[str, Any]] = {}


def _enabled() -> bool:
    if ENABLED:
        return True
    try:
        import feature_flags

        return bool(feature_flags.is_enabled("mission_control"))
    except Exception:  # pragma: no cover
        return False


def heartbeat(payload: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    agent_id = str(payload.get("agent_id", "")).lower()
    if not _ID_RE.match(agent_id):
        raise ValueError("agent_id must be a slug")
    status = payload.get("status", "coding")
    if status not in STATUSES:
        raise ValueError("status must be one of %s" % (STATUSES,))
    if agent_id not in _agents and len(_agents) >= MAX_AGENTS:
        raise ValueError("agent registry full")
    now = time.time() if now is None else now
    prev = _agents.get(agent_id, {})
    errors = int(prev.get("consecutive_errors", 0))
    errors = errors + 1 if status == "error" else 0
    agent = {
        "agent_id": agent_id,
        "host": str(payload.get("host", "unknown"))[:64],
        "task": str(payload.get("task", ""))[:200],
        "status": status,
        "files_touched": [
            str(f)[:200] for f in (payload.get("files_touched") or [])[:50]
        ],
        "tokens_used": int(payload.get("tokens_used") or 0),
        "cost_eur": float(payload.get("cost_eur") or 0.0),
        "last_log": str(payload.get("last_log", ""))[:MAX_LOG_LINE],
        "consecutive_errors": errors,
        "last_heartbeat_at": now,
        "first_seen_at": prev.get("first_seen_at", now),
    }
    _agents[agent_id] = agent
    return classify(agent, now)


def classify(agent: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    age = now - agent["last_heartbeat_at"]
    if agent["status"] == "done":
        state, attention = "done", None
    elif agent["consecutive_errors"] >= ERROR_LOOP_THRESHOLD:
        state = "error_loop"
        attention = "kill_and_rollback_recommended"
    elif age > AFK_AFTER_S:
        state, attention = "afk", "check_host"
    elif agent["status"] == "coding" and age > STUCK_AFTER_S:
        state, attention = "stuck", "check_agent"
    else:
        state, attention = agent["status"], None
    return dict(agent, state=state, heartbeat_age_s=round(age, 1), attention=attention)


def fleet(now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    agents = [classify(a, now) for a in _agents.values()]
    agents.sort(key=lambda a: (a["attention"] is None, a["agent_id"]))
    return {
        "agents": agents,
        "attention": [a["agent_id"] for a in agents if a["attention"]],
        "total_tokens": sum(a["tokens_used"] for a in agents),
        "total_cost_eur": round(sum(a["cost_eur"] for a in agents), 2),
    }


def status() -> Dict[str, Any]:
    return {
        "enabled": _enabled(),
        "agents": len(_agents),
        "stuck_after_s": STUCK_AFTER_S,
        "afk_after_s": AFK_AFTER_S,
        "error_loop_threshold": ERROR_LOOP_THRESHOLD,
    }


async def _json(request):
    try:
        return await request.json()
    except Exception:
        return None


def _disabled():
    from aiohttp import web

    return web.json_response({"error": "mission_control disabled"}, status=404)


async def mission_control_status(request):
    from aiohttp import web

    if not _enabled():
        return _disabled()
    return web.json_response(status())


async def mission_control_heartbeat(request):
    from aiohttp import web

    if not _enabled():
        return _disabled()
    payload = await _json(request)
    if not isinstance(payload, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    try:
        result = heartbeat(payload)
    except (ValueError, TypeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(result, status=422 if result["attention"] else 200)


async def mission_control_fleet(request):
    from aiohttp import web

    if not _enabled():
        return _disabled()
    return web.json_response(fleet())
