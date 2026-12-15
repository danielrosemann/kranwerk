"""Tests for the transporter zero-downtime deploy planner (idea #73)."""

from transporter_deploy import evaluate, plan


def _plan(**extra):
    payload = {
        "service": "api",
        "current_version": "v1",
        "target_version": "v2",
        **extra,
    }
    return plan(payload, now=2000.0)


def test_rolling_plan_surges_in_batches():
    result = _plan(replicas=4, max_unavailable=2)
    assert result["verdict"] == "ready"
    assert result["strategy"] == "rolling"
    assert result["zero_downtime"] is True
    assert result["min_available_replicas"] == 4
    assert result["max_total_replicas"] == 6
    actions = [s["action"] for s in result["steps"]]
    assert actions == [
        "start_new",
        "readiness_gate",
        "shift_traffic",
        "start_new",
        "readiness_gate",
        "shift_traffic",
        "verify",
    ]
    assert result["rollback_target"] == "v1"


def test_single_replica_defaults_to_blue_green():
    result = _plan(replicas=1)
    assert result["strategy"] == "blue_green"
    assert result["zero_downtime"] is True
    assert result["max_total_replicas"] == 2
    actions = [s["action"] for s in result["steps"]]
    assert actions == [
        "start_green",
        "readiness_gate",
        "switch_traffic",
        "rollback_window",
        "retire_blue",
    ]


def test_single_replica_rolling_warns_not_zero_downtime():
    result = _plan(replicas=1, strategy="rolling")
    assert result["verdict"] == "warn"
    assert result["zero_downtime"] is False
    assert any("blue_green" in w for w in result["warnings"])


def test_stateful_without_snapshot_warns():
    result = _plan(replicas=2, stateful=True)
    assert result["verdict"] == "warn"
    assert any("snapshot_id" in w for w in result["warnings"])
    ok = _plan(replicas=2, stateful=True, snapshot_id="snap-1")
    assert ok["verdict"] == "ready"


def test_invalid_plans_rejected():
    assert _plan(target_version="v1")["verdict"] == "invalid"
    assert _plan(strategy="canary")["verdict"] == "invalid"
    assert _plan(replicas="four")["verdict"] == "invalid"
    assert plan({"service": "api"})["verdict"] == "invalid"
    assert plan("nope")["verdict"] == "invalid"


def test_gate_proceeds_after_pass_streak():
    result = evaluate(
        {
            "service": "api",
            "current_version": "v1",
            "checks": ["fail", "pass", "pass", "pass"],
        },
        now=2000.0,
    )
    assert result["verdict"] == "proceed"
    assert result["pass_streak"] == 3
    assert result["rollback_target"] == "v1"


def test_gate_waits_while_undecided():
    result = evaluate(
        {"service": "api", "checks": [True, False, True], "elapsed_s": 30},
        now=2000.0,
    )
    assert result["verdict"] == "wait"
    assert result["pass_streak"] == 1


def test_gate_rollback_on_failure_streak_and_timeout():
    streak = evaluate(
        {"service": "api", "checks": ["pass", "fail", "fail", "fail"]},
        now=2000.0,
    )
    assert streak["verdict"] == "rollback_recommended"
    timeout = evaluate(
        {
            "service": "api",
            "checks": ["pass", "pass"],
            "elapsed_s": 301,
            "readiness_timeout_s": 300,
        },
        now=2000.0,
    )
    assert timeout["verdict"] == "rollback_recommended"
    assert any("timed out" in r for r in timeout["reasons"])


def test_gate_rollback_on_error_rate_with_enough_samples():
    result = evaluate(
        {
            "service": "api",
            "checks": ["pass", "pass", "pass"],
            "error_rate": 0.2,
            "error_samples": 100,
        },
        now=2000.0,
    )
    assert result["verdict"] == "rollback_recommended"
    thin = evaluate(
        {
            "service": "api",
            "checks": ["pass", "pass", "pass"],
            "error_rate": 0.2,
            "error_samples": 5,
        },
        now=2000.0,
    )
    assert thin["verdict"] == "proceed"


def test_invalid_evaluations_rejected():
    assert evaluate({"service": "api", "checks": ["maybe"]})["verdict"] == "invalid"
    assert evaluate({"checks": []})["verdict"] == "invalid"
    assert evaluate({"service": "api"})["verdict"] == "invalid"
