"""infra-pilot Meet notes pipeline (campaign 2, item 3).

Self-hosted meeting transcription instead of Otter/Fireflies/
Notion AI subscriptions: Whisper on your own VPS, summary by a
local Ollama model, data never leaves the EU box.

Advisory split: this module is the contract and the deterministic
post-processing. It takes diarized transcript segments (speaker,
start, end, text - the faster-whisper + pyannote output shape)
and produces meeting notes without any model: per-speaker talk
share, extracted action items and decisions (explicit marker
phrases, attributed to the speaker), open questions, and a
rendered docker-compose snippet for the Whisper + Ollama stack.
Running Whisper/Ollama and the upload UI are the follow-ups;
the LLM summary plugs into the notes shape defined here.
"""

import logging
import os
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

ENABLED = os.getenv("MEET_NOTES_ENABLED", "false").lower() == "true"

MAX_SEGMENTS = 5000
MAX_TEXT = 2000
_ACTION_RE = re.compile(
    r"\b(todo|action item|ich mache|ich uebernehme|ich übernehme|"
    r"i will|i'll|we need to|wir muessen|wir müssen)\b",
    re.IGNORECASE,
)
_DECISION_RE = re.compile(
    r"\b(decided|decision|beschlossen|entscheidung|wir nehmen|we go with)\b",
    re.IGNORECASE,
)


def _enabled() -> bool:
    if ENABLED:
        return True
    try:
        import feature_flags

        return bool(feature_flags.is_enabled("meet_notes"))
    except Exception:  # pragma: no cover
        return False


def _segments(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = payload.get("segments")
    if not isinstance(raw, list) or not raw:
        raise ValueError("segments must be a non-empty list")
    if len(raw) > MAX_SEGMENTS:
        raise ValueError("too many segments")
    out = []
    for seg in raw:
        if not isinstance(seg, dict):
            raise ValueError("segment must be an object")
        start, end = float(seg.get("start", 0)), float(seg.get("end", 0))
        if end < start:
            raise ValueError("segment end before start")
        out.append(
            {
                "speaker": str(seg.get("speaker", "unknown"))[:64],
                "start": start,
                "end": end,
                "text": str(seg.get("text", ""))[:MAX_TEXT].strip(),
            }
        )
    return sorted(out, key=lambda s: s["start"])


def notes(payload: Dict[str, Any]) -> Dict[str, Any]:
    segments = _segments(payload)
    talk: Dict[str, float] = {}
    actions, decisions, questions = [], [], []
    for seg in segments:
        talk[seg["speaker"]] = talk.get(seg["speaker"], 0.0) + (
            seg["end"] - seg["start"]
        )
        text = seg["text"]
        if not text:
            continue
        entry = {"speaker": seg["speaker"], "at_s": seg["start"], "text": text}
        if _ACTION_RE.search(text):
            actions.append(entry)
        if _DECISION_RE.search(text):
            decisions.append(entry)
        if text.endswith("?"):
            questions.append(entry)
    total = sum(talk.values()) or 1.0
    return {
        "title": str(payload.get("title", "Meeting"))[:200],
        "duration_s": round(max(s["end"] for s in segments), 1),
        "speakers": [
            {
                "speaker": name,
                "talk_s": round(seconds, 1),
                "share_percent": round(100.0 * seconds / total, 1),
            }
            for name, seconds in sorted(talk.items(), key=lambda kv: -kv[1])
        ],
        "action_items": actions,
        "decisions": decisions,
        "open_questions": questions,
        "segment_count": len(segments),
        "note": "Deterministic extraction; LLM summary plugs into this shape.",
    }


def render_compose(payload: Dict[str, Any]) -> Dict[str, Any]:
    model = str(payload.get("whisper_model", "large-v3"))[:64]
    llm = str(payload.get("ollama_model", "llama3.1:8b"))[:64]
    compose = (
        "# infra-pilot Meet - generated, review before deploy\n"
        "services:\n"
        "  whisper:\n"
        "    image: onerahmet/openai-whisper-asr-webservice:latest\n"
        "    environment:\n"
        "      - WHISPER__MODEL=%s\n" % model + '    ports: ["8000:8000"]\n'
        "  ollama:\n"
        "    image: ollama/ollama:latest\n"
        "    environment:\n"
        "      - OLLAMA_MODEL=%s\n" % llm + '    ports: ["11434:11434"]\n'
        '    volumes: ["ollama:/root/.ollama"]\n'
        "volumes:\n"
        "  ollama:\n"
    )
    return {
        "format": "docker-compose",
        "compose": compose,
        "note": "Self-hosted EU; no audio leaves this host.",
    }


def status() -> Dict[str, Any]:
    return {
        "enabled": _enabled(),
        "max_segments": MAX_SEGMENTS,
        "extracts": [
            "action_items",
            "decisions",
            "open_questions",
            "speaker_talk_share",
        ],
    }


async def _json(request):
    try:
        return await request.json()
    except Exception:
        return None


def _disabled():
    from aiohttp import web

    return web.json_response({"error": "meet_notes disabled"}, status=404)


async def meet_status(request):
    from aiohttp import web

    if not _enabled():
        return _disabled()
    return web.json_response(status())


async def meet_notes_handler(request):
    from aiohttp import web

    if not _enabled():
        return _disabled()
    payload = await _json(request)
    if not isinstance(payload, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    try:
        return web.json_response(notes(payload))
    except (ValueError, TypeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)


async def meet_compose_handler(request):
    from aiohttp import web

    if not _enabled():
        return _disabled()
    payload = await _json(request)
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    return web.json_response(render_compose(payload))
