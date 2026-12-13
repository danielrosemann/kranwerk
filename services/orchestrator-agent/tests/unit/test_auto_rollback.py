"""Tests for the auto-rollback advisor (idea #29)."""

import auto_rollback
from auto_rollback import AutoRollbackAdvisor


def _advisor_with_deployment(**overrides):
    advisor = AutoRollbackAdvisor()
    payload = {
        "deployment_id": "dep-1",
        "workload_id": "app-1",
        "version": "v2",
        "previous_version": "v1",
    }
    payload.update(overrides)
    result = advisor.register(payload, now=1000.0)
    assert result["verdict"] == "watching"
    return advisor


def _fail(advisor, now):
    return advisor.evaluate({"deployment_id": "dep-1", "status": "failed"}, now=now)


def test_register_requires_workload_and_version():
    advisor = AutoRollbackAdvisor()
    assert advisor.register({}, now=0.0)["verdict"] == "invalid"
    assert advisor.register({"workload_id": "a"}, now=0.0)["verdict"] == "invalid"
    assert advisor.register("nope", now=0.0)["verdict"] == "invalid"


def test_duplicate_deployment_rejected():
    advisor = _advisor_with_deployment()
    again = advisor.register(
        {"deployment_id": "dep-1", "workload_id": "app-1", "version": "v3"},
        now=1001.0,
    )
    assert again["verdict"] == "invalid"


def test_three_failures_recommend_rollback_once():
    advisor = _advisor_with_deployment()
    assert _fail(advisor, 1010.0)["verdict"] == "degraded"
    assert _fail(advisor, 1020.0)["verdict"] == "degraded"
    third = _fail(advisor, 1030.0)
    assert third["verdict"] == "rollback-recommended"
    assert third["recommended_action"] == "rollback"
    assert "v1" in third["reason"]
    # Exactly one recommendation: further samples only observe.
    fourth = _fail(advisor, 1040.0)
    assert fourth["recommended_action"] == "observe"


def test_pass_resets_streak_and_unknown_is_neutral():
    advisor = _advisor_with_deployment()
    _fail(advisor, 1010.0)
    _fail(advisor, 1020.0)
    unknown = advisor.evaluate(
        {"deployment_id": "dep-1", "status": "unknown"}, now=1030.0
    )
    assert unknown["consecutive_failures"] == 2
    passed = advisor.evaluate(
        {"deployment_id": "dep-1", "status": "passed"}, now=1040.0
    )
    assert passed["consecutive_failures"] == 0
    assert _fail(advisor, 1050.0)["verdict"] == "degraded"


def test_watch_window_expiry_marks_stable():
    advisor = _advisor_with_deployment()
    late = _fail(advisor, 1000.0 + auto_rollback.WATCH_WINDOW_SECONDS + 1)
    assert late["verdict"] == "stable"
    assert late["recommended_action"] == "none"


def test_no_rollback_target_escalates():
    advisor = _advisor_with_deployment(previous_version=None)
    _fail(advisor, 1010.0)
    _fail(advisor, 1020.0)
    third = _fail(advisor, 1030.0)
    assert third["verdict"] == "escalated"
    assert third["recommended_action"] == "warn-operator"


def test_snapshot_id_counts_as_target():
    advisor = _advisor_with_deployment(previous_version=None, snapshot_id="snap-42")
    _fail(advisor, 1010.0)
    _fail(advisor, 1020.0)
    third = _fail(advisor, 1030.0)
    assert third["verdict"] == "rollback-recommended"
    assert "snap-42" in third["reason"]


def test_protected_workload_escalates(monkeypatch):
    monkeypatch.setattr(auto_rollback, "PROTECTED", {"app-1"})
    advisor = _advisor_with_deployment()
    _fail(advisor, 1010.0)
    _fail(advisor, 1020.0)
    third = _fail(advisor, 1030.0)
    assert third["verdict"] == "escalated"
    assert third["protected"] is True


def test_action_off_warns_only(monkeypatch):
    monkeypatch.setattr(auto_rollback, "ACTION", "off")
    advisor = _advisor_with_deployment()
    _fail(advisor, 1010.0)
    _fail(advisor, 1020.0)
    third = _fail(advisor, 1030.0)
    assert third["verdict"] == "degraded"
    assert third["recommended_action"] == "warn-operator"


def test_unknown_deployment_is_invalid():
    advisor = AutoRollbackAdvisor()
    result = advisor.evaluate({"deployment_id": "ghost", "status": "failed"}, now=0.0)
    assert result["verdict"] == "invalid"


def test_status_exposes_history():
    advisor = _advisor_with_deployment()
    _fail(advisor, 1010.0)
    status = advisor.status()
    dep = status["deployments"]["dep-1"]
    assert dep["state"] == "watching"
    assert dep["history"][-1]["verdict"] == "degraded"
