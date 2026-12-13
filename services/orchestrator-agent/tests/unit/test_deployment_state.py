"""Tests for the deployment state machine (idea #56)."""

from deployment_state import DeploymentStateMachine, resolve_signals


def test_dead_container_beats_green_signals():
    result = resolve_signals(
        {"api": "deployed", "container": "crashloop", "health": "passed"}
    )
    assert result["state"] == "failed"
    assert result["conflict"] is True


def test_health_failure_degrades_then_fails_when_sustained():
    degraded = resolve_signals(
        {"api": "deployed", "container": "running", "health": "failed"}
    )
    assert degraded["state"] == "degraded"
    assert degraded["conflict"] is True
    failed = resolve_signals(
        {
            "api": "deployed",
            "container": "running",
            "health": "failed",
            "sustained_failure": True,
        }
    )
    assert failed["state"] == "failed"


def test_api_failure_with_green_runtime_is_unknown_conflict():
    result = resolve_signals(
        {"api": "failed", "container": "running", "health": "passed"}
    )
    assert result["state"] == "unknown"
    assert result["conflict"] is True


def test_all_green_is_healthy_and_missing_is_unknown():
    assert (
        resolve_signals({"container": "running", "health": "passed"})["state"]
        == "healthy"
    )
    assert resolve_signals({})["state"] == "unknown"
    assert resolve_signals({"api": "deployed"})["state"] == "verifying"


def test_legal_transition_path():
    machine = DeploymentStateMachine()
    for target in ("deploying", "verifying", "healthy", "degraded", "healthy"):
        result = machine.transition({"deployment_id": "d1", "to": target}, now=1000.0)
        assert result["verdict"] == "ok", result
    assert machine.status()["deployments"]["d1"]["state"] == "healthy"


def test_illegal_transition_rejected_with_reason():
    machine = DeploymentStateMachine()
    machine.transition({"deployment_id": "d1", "to": "deploying"}, now=1.0)
    machine.transition({"deployment_id": "d1", "to": "verifying"}, now=2.0)
    machine.transition({"deployment_id": "d1", "to": "healthy"}, now=3.0)
    rejected = machine.transition({"deployment_id": "d1", "to": "deploying"}, now=4.0)
    assert rejected["verdict"] == "rejected"
    assert rejected["state"] == "healthy"


def test_rolled_back_is_terminal():
    machine = DeploymentStateMachine()
    machine.transition({"deployment_id": "d1", "to": "failed"}, now=1.0)
    machine.transition({"deployment_id": "d1", "to": "rolled-back"}, now=2.0)
    rejected = machine.transition({"deployment_id": "d1", "to": "deploying"}, now=3.0)
    assert rejected["verdict"] == "rejected"
    assert "terminal" in rejected["reason"]


def test_resolve_applies_and_records_conflict():
    machine = DeploymentStateMachine()
    machine.transition({"deployment_id": "d1", "to": "deploying"}, now=1.0)
    machine.transition({"deployment_id": "d1", "to": "verifying"}, now=2.0)
    result = machine.resolve(
        {
            "deployment_id": "d1",
            "api": "deployed",
            "container": "exited",
            "health": "passed",
        },
        now=3.0,
    )
    assert result["state"] == "failed"
    assert result["conflict"] is True
    history = machine.status()["deployments"]["d1"]["history"]
    assert history[-1]["conflict"] is True


def test_invalid_payloads():
    machine = DeploymentStateMachine()
    assert machine.transition({})["verdict"] == "invalid"
    assert (
        machine.transition({"deployment_id": "d", "to": "banana"})["verdict"]
        == "invalid"
    )
    assert machine.resolve({})["verdict"] == "invalid"
