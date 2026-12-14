"""Tests for the load-test result registry (idea #37)."""

from load_test_results import LoadTestRegistry


def _run(**overrides):
    run = {"scenario": "smoke", "target": "staging", "vus": 2,
           "duration_seconds": 45, "requests_per_second": 100,
           "p95_ms": 200, "error_rate_percent": 0.0}
    run.update(overrides)
    return run


def _registry(tmp_path):
    return LoadTestRegistry(store_path=str(tmp_path / "load.json"))


def test_validation(tmp_path):
    registry = _registry(tmp_path)
    assert registry.record({})["verdict"] == "invalid"
    assert registry.record(_run(p95_ms="fast"))["verdict"] == "invalid"
    assert registry.record(_run(error_rate_percent=101))["verdict"] == "invalid"
    assert registry.record(_run(vus=0))["verdict"] == "invalid"
    missing = _run()
    del missing["p95_ms"]
    assert registry.record(missing)["verdict"] == "invalid"


def test_first_runs_recorded_not_judged(tmp_path):
    registry = _registry(tmp_path)
    assert registry.record(_run())["verdict"] == "unknown"
    assert registry.record(_run())["verdict"] == "unknown"
    assert registry.record(_run())["verdict"] == "ok"


def test_p95_deviation_and_regression(tmp_path):
    registry = _registry(tmp_path)
    for _ in range(3):
        registry.record(_run())
    deviation = registry.record(_run(p95_ms=260))
    assert deviation["verdict"] == "deviation"
    regression = registry.record(_run(p95_ms=400))
    assert regression["verdict"] == "regression"
    assert regression["findings"][0]["metric"] == "p95_ms"


def test_error_rate_and_throughput_and_resources(tmp_path):
    registry = _registry(tmp_path)
    for _ in range(3):
        registry.record(_run(cpu_peak_percent=40))
    result = registry.record(_run(error_rate_percent=2.5,
                                  requests_per_second=50,
                                  cpu_peak_percent=80))
    assert result["verdict"] == "regression"
    metrics = {f["metric"] for f in result["findings"]}
    assert metrics == {"error_rate_percent", "requests_per_second",
                       "cpu_peak_percent"}


def test_baseline_is_per_scenario_and_target(tmp_path):
    registry = _registry(tmp_path)
    for _ in range(3):
        registry.record(_run())
    assert registry.record(_run(target="other"))["verdict"] == "unknown"
    assert registry.history("smoke", "staging")["baseline"]["p95_ms"] == 200
    assert registry.history("nope", "staging")["verdict"] == "invalid"
    assert registry.status()["series"]["smoke@staging"]["runs"] == 3


def test_persistence_roundtrip(tmp_path):
    registry = _registry(tmp_path)
    registry.record(_run(git_sha="abc123"))
    reloaded = _registry(tmp_path)
    assert reloaded.status()["series"]["smoke@staging"]["last"]["git_sha"] == "abc123"
