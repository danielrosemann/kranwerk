"""Flaky-test registry with reproducible rerun plans (idea #60).

#60 (``time-loop-integration-tests``): integration tests repeat the
same time loop. Today a red CI run leaves no usable trace in the
orchestrator — nothing records per-test outcomes across runs, so
"did this exact test already pass on this exact SHA?" (the proof
that a failure is flaky, not a regression) is unanswerable, and a
rerun starts from whatever fixtures/versions happen to be current.

Model: ingest one finished run (suite, git SHA, environment
versions, per-case outcome/duration/fixture seed/log reference).
The registry keeps capped, JSON-persisted history per
(suite, test) and classifies each test:

- ``stable_pass`` / ``stable_fail`` — one outcome only,
- ``flaky`` — pass and fail both seen; ``proven_flaky`` when both
  happened on the *same* git SHA,
- ``unknown`` — fewer than 3 observations; recorded, not judged.

For the failed/error cases of a run it emits a rerun plan that
pins the original fixture seed, environment versions and log
reference, so the loop repeats the same conditions instead of
approximating them. Quarantine is only ever a recommendation
(flaky, flip rate >= 30%, >= 5 observations). Advisory only: this
module never executes a test or a rerun itself; CI / the operator
run the plan, exactly as today.
"""

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("FLAKY_TESTS_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv("FLAKY_TESTS_STORE", "flaky_tests.json")
HISTORY_LIMIT = 50
MAX_CASES = 500
OUTCOMES = ("pass", "fail", "error", "skip")


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("flaky_tests", default=False)
    except Exception:
        return False


class FlakyTestRegistry:
    def __init__(self, store_path: Optional[str] = None) -> None:
        self._store_path = store_path or STORE_PATH
        self._tests: Dict[str, List[Dict[str, Any]]] = {}
        self._load()

    def _load(self) -> None:
        try:
            with open(self._store_path, encoding="utf-8") as fh:
                self._tests = json.load(fh).get("tests", {})
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        tmp = self._store_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"tests": self._tests}, fh)
            os.replace(tmp, self._store_path)
        except OSError:
            logger.warning("flaky_tests: could not persist", exc_info=True)

    @staticmethod
    def _key(suite: str, name: str) -> str:
        return f"{suite}::{name}"

    def record(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        suite = str(payload.get("suite") or "").strip()
        sha = str(payload.get("git_sha") or "").strip()[:64]
        cases = payload.get("cases")
        if not suite or not sha:
            return {"verdict": "invalid", "reason": "Needs suite and git_sha."}
        if not isinstance(cases, list) or not cases or len(cases) > MAX_CASES:
            return {
                "verdict": "invalid",
                "reason": f"cases must be a list of 1..{MAX_CASES}.",
            }
        versions = payload.get("versions") or {}
        if not isinstance(versions, dict) or len(versions) > 32:
            return {"verdict": "invalid", "reason": "versions must be an object."}
        versions = {str(k)[:64]: str(v)[:64] for k, v in versions.items()}
        at = time.time() if now is None else now

        parsed, seen = [], set()
        for case in cases:
            if not isinstance(case, dict):
                return {"verdict": "invalid", "reason": "Each case must be an object."}
            name = str(case.get("name") or "").strip()
            outcome = str(case.get("outcome") or "").strip()
            if not name or len(name) > 512 or outcome not in OUTCOMES:
                return {
                    "verdict": "invalid",
                    "reason": "Each case needs a name and a valid outcome.",
                }
            if name in seen:
                return {"verdict": "invalid", "reason": f"Duplicate case {name!r}."}
            seen.add(name)
            entry: Dict[str, Any] = {
                "at": at,
                "git_sha": sha,
                "outcome": outcome,
                "versions": versions,
            }
            for field in ("fixture_seed", "log_ref"):
                value = case.get(field)
                if isinstance(value, (str, int)) and not isinstance(value, bool):
                    entry[field] = str(value)[:512]
            duration = case.get("duration_ms")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                if not 0 <= duration <= 86400000:
                    return {"verdict": "invalid", "reason": "duration_ms out of range."}
                entry["duration_ms"] = float(duration)
            parsed.append((name, entry))

        classifications, rerun_plan = {}, []
        for name, entry in parsed:
            history = self._tests.setdefault(self._key(suite, name), [])
            history.append(entry)
            del history[:-HISTORY_LIMIT]
            classifications[name] = self._classify(history)
            if entry["outcome"] in ("fail", "error"):
                rerun_plan.append(
                    {
                        "name": name,
                        "rerun_selector": name,
                        "git_sha": sha,
                        "fixture_seed": entry.get("fixture_seed"),
                        "versions": versions,
                        "log_ref": entry.get("log_ref"),
                        "classification": classifications[name]["classification"],
                        "attempts": 3,
                    }
                )
        self._save()
        failed = [n for n, e in parsed if e["outcome"] in ("fail", "error")]
        flaky_failed = [
            n for n in failed if classifications[n]["classification"] == "flaky"
        ]
        if failed and len(flaky_failed) == len(failed):
            verdict = "flaky_only"
            reason = "All failures are known-flaky tests; rerun plan pinned."
        elif failed:
            verdict = "failures"
            reason = "Run has failures that are not proven flaky."
        else:
            verdict, reason = "ok", "No failed or error cases in this run."
        return {
            "verdict": verdict,
            "reason": reason,
            "suite": suite,
            "git_sha": sha,
            "cases_recorded": len(parsed),
            "failed": failed,
            "classifications": classifications,
            "rerun_plan": rerun_plan,
        }

    @staticmethod
    def _classify(history: List[Dict[str, Any]]) -> Dict[str, Any]:
        decisive = [h for h in history if h["outcome"] in ("pass", "fail", "error")]
        passes = [h for h in decisive if h["outcome"] == "pass"]
        fails = [h for h in decisive if h["outcome"] != "pass"]
        flips = sum(
            1
            for a, b in zip(decisive, decisive[1:])
            if (a["outcome"] == "pass") != (b["outcome"] == "pass")
        )
        flip_rate = flips / (len(decisive) - 1) if len(decisive) > 1 else 0.0
        proven = bool({h["git_sha"] for h in passes} & {h["git_sha"] for h in fails})
        if len(decisive) < 3:
            classification = "unknown"
        elif passes and fails:
            classification = "flaky"
        elif fails:
            classification = "stable_fail"
        else:
            classification = "stable_pass"
        return {
            "classification": classification,
            "observations": len(decisive),
            "passes": len(passes),
            "fails": len(fails),
            "flips": flips,
            "flip_rate": round(flip_rate, 3),
            "proven_flaky": proven,
            "recommend_quarantine": bool(
                classification == "flaky" and len(decisive) >= 5 and flip_rate >= 0.3
            ),
        }

    def report(self, suite: str) -> Dict[str, Any]:
        prefix = f"{suite}::"
        tests = {
            key[len(prefix) :]: self._classify(history)
            for key, history in sorted(self._tests.items())
            if key.startswith(prefix)
        }
        if not tests:
            return {"verdict": "invalid", "reason": f"No tests for suite {suite!r}."}
        return {
            "suite": suite,
            "tests": tests,
            "flaky": [n for n, c in tests.items() if c["classification"] == "flaky"],
            "quarantine_recommended": [
                n for n, c in tests.items() if c["recommend_quarantine"]
            ],
        }

    def status(self) -> Dict[str, Any]:
        suites: Dict[str, Dict[str, int]] = {}
        for key, history in self._tests.items():
            suite = key.split("::", 1)[0]
            bucket = suites.setdefault(suite, {"tests": 0, "flaky": 0})
            bucket["tests"] += 1
            if self._classify(history)["classification"] == "flaky":
                bucket["flaky"] += 1
        return {"suites": dict(sorted(suites.items()))}


registry = FlakyTestRegistry()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def flaky_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "flaky-tests disabled"}, status=404)
    return web.json_response(registry.status())


async def flaky_record(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "flaky-tests disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = registry.record(body)
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] == "failures":
        status = 422
    else:
        status = 201
    return web.json_response(result, status=status)


async def flaky_report(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "flaky-tests disabled"}, status=404)
    result = registry.report(request.query.get("suite", ""))
    return web.json_response(
        result, status=404 if result.get("verdict") == "invalid" else 200
    )
