"""Load-test result registry with baseline deviation checks (idea #37).

#37 (``bigfoot-scale-testing``): load tests leave hard-to-find
traces. The k6 scenarios already exist (``tests/load/k6/``: smoke /
soak / spike, CI workflow, Makefile targets), but their results end
as a gitignored ``loadtest-results.json`` or a workflow artifact —
nothing stores runs, records the resource usage during a run, or
compares a run against previous ones, so a p95 that quietly doubled
between releases is invisible.

Model: ingest one finished run's summary (scenario, target, VUs,
duration, requests/sec, p95/p99 latency, error rate, optional
CPU/memory peaks and git SHA). The registry keeps runs per
(scenario, target), capped and JSON-persisted, and compares each
new run against the median of the previous runs for the same pair:

- p95 latency up >20% = deviation, >50% = regression,
- error rate above 1% absolute, or up >0.5 points vs baseline,
- throughput down >20% at comparable VUs,
- CPU/memory peak up >25 points vs baseline (resource trace).

Verdict: ``ok`` / ``deviation`` / ``regression`` / ``unknown``
(no baseline yet — first runs are recorded, not judged). Advisory
only: this module never starts k6 or any load itself; executing
scenarios stays with CI / the operator, exactly as today.
"""

import json
import logging
import os
import statistics
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("LOAD_TEST_RESULTS_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv("LOAD_TEST_RESULTS_STORE", "load_test_results.json")
RUN_LIMIT = 200
BASELINE_RUNS = 5

_NUMERIC = {
    "vus": (0, 100000),
    "duration_seconds": (0, 86400),
    "requests_per_second": (0, 10000000),
    "p95_ms": (0, 3600000),
    "p99_ms": (0, 3600000),
    "error_rate_percent": (0, 100),
    "cpu_peak_percent": (0, 10000),
    "memory_peak_percent": (0, 100),
}
_REQUIRED = (
    "vus",
    "duration_seconds",
    "requests_per_second",
    "p95_ms",
    "error_rate_percent",
)


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("load_test_results", default=False)
    except Exception:
        return False


class LoadTestRegistry:
    def __init__(self, store_path: Optional[str] = None) -> None:
        self._store_path = store_path or STORE_PATH
        self._runs: Dict[str, List[Dict[str, Any]]] = {}
        self._load()

    def _load(self) -> None:
        try:
            with open(self._store_path, encoding="utf-8") as fh:
                self._runs = json.load(fh).get("runs", {})
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        tmp = self._store_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"runs": self._runs}, fh)
            os.replace(tmp, self._store_path)
        except OSError:
            logger.warning("load_test_results: could not persist", exc_info=True)

    @staticmethod
    def _key(scenario: str, target: str) -> str:
        return f"{scenario}@{target}"

    def record(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        scenario = str(payload.get("scenario") or "").strip()
        target = str(payload.get("target") or "").strip()
        if not scenario or not target:
            return {"verdict": "invalid", "reason": "Needs scenario and target."}
        run: Dict[str, Any] = {
            "scenario": scenario,
            "target": target,
            "at": time.time() if now is None else now,
        }
        for field, (low, high) in _NUMERIC.items():
            value = payload.get(field)
            if value is None:
                if field in _REQUIRED:
                    return {"verdict": "invalid", "reason": f"{field} is required."}
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return {"verdict": "invalid", "reason": f"{field} must be a number."}
            if not (low <= value <= high) or (
                field in _REQUIRED and value == 0 and field != "error_rate_percent"
            ):
                return {
                    "verdict": "invalid",
                    "reason": f"{field} out of range ({low}..{high}).",
                }
            run[field] = float(value)
        sha = payload.get("git_sha")
        if isinstance(sha, str) and sha:
            run["git_sha"] = sha[:64]

        key = self._key(scenario, target)
        history = self._runs.setdefault(key, [])
        baseline = self._baseline(history)
        findings = self._compare(run, baseline) if baseline else []
        history.append(run)
        del history[:-RUN_LIMIT]
        self._save()

        if baseline is None:
            verdict = "unknown"
            reason = (
                "No baseline for this scenario/target yet; run recorded, " "not judged."
            )
        elif any(f["severity"] == "regression" for f in findings):
            verdict, reason = "regression", "Run regressed vs baseline median."
        elif findings:
            verdict, reason = "deviation", "Run deviates from baseline median."
        else:
            verdict, reason = "ok", "Run within baseline tolerances."
        return {
            "verdict": verdict,
            "reason": reason,
            "run": run,
            "baseline": baseline,
            "findings": findings,
            "runs_recorded": len(history),
        }

    @staticmethod
    def _baseline(history: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        recent = history[-BASELINE_RUNS:]
        if len(recent) < 2:
            return None
        baseline: Dict[str, Any] = {"runs": len(recent)}
        for field in _NUMERIC:
            values = [r[field] for r in recent if field in r]
            if values:
                baseline[field] = statistics.median(values)
        return baseline

    @staticmethod
    def _compare(run: Dict[str, Any], baseline: Dict[str, Any]) -> List[Dict[str, Any]]:
        findings = []

        def add(metric: str, severity: str, detail: str) -> None:
            findings.append({"metric": metric, "severity": severity, "detail": detail})

        base_p95 = baseline.get("p95_ms")
        if base_p95:
            ratio = run["p95_ms"] / base_p95
            if ratio > 1.5:
                add(
                    "p95_ms",
                    "regression",
                    f"p95 {run['p95_ms']:.0f}ms vs baseline {base_p95:.0f}ms "
                    f"(+{(ratio - 1):.0%}).",
                )
            elif ratio > 1.2:
                add(
                    "p95_ms",
                    "deviation",
                    f"p95 {run['p95_ms']:.0f}ms vs baseline {base_p95:.0f}ms "
                    f"(+{(ratio - 1):.0%}).",
                )
        if run["error_rate_percent"] > 1.0:
            add(
                "error_rate_percent",
                "regression",
                f"Error rate {run['error_rate_percent']:.2f}% exceeds 1%.",
            )
        elif run["error_rate_percent"] - baseline.get("error_rate_percent", 0) > 0.5:
            add(
                "error_rate_percent",
                "deviation",
                f"Error rate {run['error_rate_percent']:.2f}% vs baseline "
                f"{baseline['error_rate_percent']:.2f}%.",
            )
        base_rps, base_vus = baseline.get("requests_per_second"), baseline.get("vus")
        if base_rps and base_vus and abs(run["vus"] - base_vus) <= 0.1 * base_vus:
            if run["requests_per_second"] < 0.8 * base_rps:
                add(
                    "requests_per_second",
                    "deviation",
                    f"Throughput {run['requests_per_second']:.0f} rps vs baseline "
                    f"{base_rps:.0f} rps at comparable VUs.",
                )
        for field in ("cpu_peak_percent", "memory_peak_percent"):
            if field in run and field in baseline:
                if run[field] - baseline[field] > 25:
                    add(
                        field,
                        "deviation",
                        f"{field} {run[field]:.0f}% vs baseline "
                        f"{baseline[field]:.0f}%.",
                    )
        return findings

    def history(self, scenario: str, target: str) -> Dict[str, Any]:
        runs = self._runs.get(self._key(scenario, target))
        if runs is None:
            return {
                "verdict": "invalid",
                "reason": f"No runs for {scenario!r} on {target!r}.",
            }
        return {
            "scenario": scenario,
            "target": target,
            "runs": runs,
            "baseline": self._baseline(runs),
        }

    def status(self) -> Dict[str, Any]:
        return {
            "series": {
                key: {
                    "runs": len(runs),
                    "last": runs[-1] if runs else None,
                    "baseline": self._baseline(runs),
                }
                for key, runs in sorted(self._runs.items())
            }
        }


registry = LoadTestRegistry()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def load_test_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "load-test-results disabled"}, status=404)
    return web.json_response(registry.status())


async def load_test_record(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "load-test-results disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = registry.record(body)
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] in ("deviation", "regression"):
        status = 422
    else:
        status = 201
    return web.json_response(result, status=status)


async def load_test_history(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "load-test-results disabled"}, status=404)
    result = registry.history(
        request.query.get("scenario", ""), request.query.get("target", "")
    )
    return web.json_response(
        result, status=404 if result["verdict"] == "invalid" else 200
    )
