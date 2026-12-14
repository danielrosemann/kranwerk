"""Tests for the flaky-test registry (idea #60)."""

from flaky_tests import FlakyTestRegistry


def _run(outcome="pass", sha="abc123", **case_overrides):
    case = {"name": "test_checkout", "outcome": outcome}
    case.update(case_overrides)
    return {
        "suite": "orchestrator",
        "git_sha": sha,
        "versions": {"python": "3.12"},
        "cases": [case],
    }


def _registry(tmp_path):
    return FlakyTestRegistry(store_path=str(tmp_path / "flaky.json"))


def test_first_runs_are_unknown_not_judged(tmp_path):
    reg = _registry(tmp_path)
    result = reg.record(_run("fail"))
    info = result["classifications"]["test_checkout"]
    assert info["classification"] == "unknown"
    assert result["verdict"] == "failures"


def test_same_sha_pass_and_fail_is_proven_flaky(tmp_path):
    reg = _registry(tmp_path)
    reg.record(_run("pass"))
    reg.record(_run("fail"))
    result = reg.record(_run("pass"))
    info = result["classifications"]["test_checkout"]
    assert info["classification"] == "flaky"
    assert info["proven_flaky"] is True


def test_flaky_across_shas_is_not_proven(tmp_path):
    reg = _registry(tmp_path)
    reg.record(_run("pass", sha="aaa"))
    reg.record(_run("fail", sha="bbb"))
    result = reg.record(_run("pass", sha="ccc"))
    info = result["classifications"]["test_checkout"]
    assert info["classification"] == "flaky"
    assert info["proven_flaky"] is False


def test_stable_fail_is_not_flaky(tmp_path):
    reg = _registry(tmp_path)
    for sha in ("a", "b", "c"):
        result = reg.record(_run("fail", sha=sha))
    info = result["classifications"]["test_checkout"]
    assert info["classification"] == "stable_fail"
    assert info["recommend_quarantine"] is False


def test_rerun_plan_pins_seed_versions_and_log(tmp_path):
    reg = _registry(tmp_path)
    result = reg.record(
        _run("error", fixture_seed=42, log_ref="ci/run/7", duration_ms=1200)
    )
    plan = result["rerun_plan"]
    assert len(plan) == 1
    assert plan[0]["fixture_seed"] == "42"
    assert plan[0]["versions"] == {"python": "3.12"}
    assert plan[0]["log_ref"] == "ci/run/7"
    assert plan[0]["attempts"] == 3


def test_quarantine_only_recommended_for_frequent_flips(tmp_path):
    reg = _registry(tmp_path)
    for outcome in ("pass", "fail", "pass", "fail", "pass"):
        result = reg.record(_run(outcome))
    info = result["classifications"]["test_checkout"]
    assert info["flip_rate"] == 1.0
    assert info["recommend_quarantine"] is True
    report = reg.report("orchestrator")
    assert report["quarantine_recommended"] == ["test_checkout"]


def test_all_flaky_failures_verdict(tmp_path):
    reg = _registry(tmp_path)
    reg.record(_run("pass"))
    reg.record(_run("fail"))
    reg.record(_run("pass"))
    result = reg.record(_run("fail"))
    assert result["verdict"] == "flaky_only"


def test_invalid_payloads_rejected(tmp_path):
    reg = _registry(tmp_path)
    assert reg.record({"suite": "x"})["verdict"] == "invalid"
    assert reg.record(_run("exploded"))["verdict"] == "invalid"
    dup = _run()
    dup["cases"] = dup["cases"] * 2
    assert reg.record(dup)["verdict"] == "invalid"
    assert reg.report("nope")["verdict"] == "invalid"
