"""Tests for the SLO / error-budget tracker (ideas #22 + #99)."""

from slo_budget import SloBudgetTracker


def _tracker(tmp_path):
    tracker = SloBudgetTracker(store_path=str(tmp_path / "slo.json"))
    result = tracker.register(
        {"service": "api", "target_percent": 99.0, "window_seconds": 3600}
    )
    assert result["verdict"] == "ok"
    return tracker


def _feed(tracker, successes, failures, start=1000.0):
    now = start
    for _ in range(successes):
        tracker.record({"service": "api", "success": True}, now=now)
        now += 1
    result = None
    for _ in range(failures):
        result = tracker.record({"service": "api", "success": False}, now=now)
        now += 1
    return result or tracker.report("api", now=now)


def test_register_validation(tmp_path):
    tracker = SloBudgetTracker(store_path=str(tmp_path / "slo.json"))
    assert tracker.register({})["verdict"] == "invalid"
    assert (
        tracker.register({"service": "a", "target_percent": 100})["verdict"]
        == "invalid"
    )
    assert (
        tracker.register({"service": "a", "target_percent": "x"})["verdict"]
        == "invalid"
    )


def test_healthy_budget(tmp_path):
    tracker = _tracker(tmp_path)
    result = _feed(tracker, 999, 1)  # 0.1% failures at 99% target
    assert result["verdict"] == "healthy"
    assert result["budget_consumed_ratio"] < 0.75


def test_exhausted_budget_recommends_freeze(tmp_path):
    tracker = _tracker(tmp_path)
    result = _feed(tracker, 90, 10)  # 10% failures >> 1% budget
    assert result["verdict"] == "exhausted"
    assert result["recommended_action"] == "recommend-deploy-freeze"
    assert result["budget_remaining_ratio"] == 0.0


def test_at_risk_near_budget_limit(tmp_path):
    tracker = _tracker(tmp_path)
    # 8 failures / 1000 events = 80% of the 1% budget.
    result = _feed(tracker, 992, 8)
    assert result["verdict"] == "at-risk"


def test_no_events_is_unknown(tmp_path):
    tracker = _tracker(tmp_path)
    result = tracker.report("api", now=1000.0)
    assert result["verdict"] == "unknown"
    assert result["availability_percent"] is None


def test_window_excludes_old_events(tmp_path):
    tracker = _tracker(tmp_path)
    _feed(tracker, 0, 50, start=0.0)
    result = tracker.report("api", now=100000.0)
    assert result["events_total"] == 0
    assert result["verdict"] == "unknown"


def test_record_requires_registered_service_and_bool(tmp_path):
    tracker = _tracker(tmp_path)
    assert tracker.record({"service": "ghost", "success": True})["verdict"] == "invalid"
    assert tracker.record({"service": "api", "success": "yes"})["verdict"] == "invalid"


def test_latency_degradation_suggestion(tmp_path):
    tracker = _tracker(tmp_path)
    now = 1000.0
    for _ in range(10):
        tracker.record({"service": "api", "success": True, "latency_ms": 100}, now=now)
        now += 1
    result = None
    for _ in range(10):
        result = tracker.record(
            {"service": "api", "success": True, "latency_ms": 300}, now=now
        )
        now += 1
    assert result["suggestion"] is not None
    assert "100ms" in result["suggestion"]


def test_persistence_roundtrip(tmp_path):
    tracker = _tracker(tmp_path)
    _feed(tracker, 10, 1)
    reloaded = SloBudgetTracker(store_path=str(tmp_path / "slo.json"))
    result = reloaded.report("api", now=2000.0)
    assert result["events_total"] == 11
    assert result["events_failed"] == 1
