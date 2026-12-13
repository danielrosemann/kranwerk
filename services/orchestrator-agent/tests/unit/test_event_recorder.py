"""Tests for the postmortem event recorder (idea #12)."""

import json

from event_recorder import EventRecorder


def _recorder(tmp_path):
    return EventRecorder(store_path=str(tmp_path / "events.json"))


def _seed(recorder):
    recorder.record(
        {
            "service": "api",
            "kind": "deployment",
            "summary": "v1.4.2 deployed",
            "at": 1000.0,
        },
        now=1000.0,
    )
    recorder.record(
        {
            "service": "api",
            "kind": "config_change",
            "summary": "pool size 10 -> 2",
            "at": 1600.0,
        },
        now=1600.0,
    )
    recorder.record(
        {
            "service": "api",
            "kind": "health",
            "summary": "health check failed",
            "at": 2200.0,
        },
        now=2200.0,
    )
    recorder.record(
        {
            "service": "web",
            "kind": "deployment",
            "summary": "unrelated service",
            "at": 2100.0,
        },
        now=2100.0,
    )


def test_record_and_timeline_ordering(tmp_path):
    recorder = _recorder(tmp_path)
    _seed(recorder)
    events = recorder.timeline(service="api")
    assert [e["kind"] for e in events] == [
        "deployment",
        "config_change",
        "health",
    ]
    assert recorder.timeline(service="api", kind="health")[0]["at"] == 2200.0
    assert len(recorder.timeline(since=1500.0, until=2150.0)) == 2


def test_postmortem_correlates_candidates_closest_first(tmp_path):
    recorder = _recorder(tmp_path)
    _seed(recorder)
    result = recorder.postmortem(
        {"service": "api", "at": 2200.0, "window_s": 3600}, now=3000.0
    )
    assert result["verdict"] == "ok"
    candidates = result["candidate_changes"]
    assert [c["kind"] for c in candidates] == ["config_change", "deployment"]
    assert candidates[0]["seconds_before_incident"] == 600.0
    assert "not proven causes" in result["note"]


def test_state_before_is_latest_per_kind(tmp_path):
    recorder = _recorder(tmp_path)
    _seed(recorder)
    recorder.record(
        {
            "service": "api",
            "kind": "deployment",
            "summary": "v1.4.3 after incident",
            "at": 4000.0,
        },
        now=4000.0,
    )
    result = recorder.postmortem({"service": "api", "at": 2200.0}, now=5000.0)
    assert result["state_before"]["deployment"]["summary"] == "v1.4.2 deployed"
    assert result["state_before"]["health"]["at"] == 2200.0


def test_window_excludes_old_changes(tmp_path):
    recorder = _recorder(tmp_path)
    _seed(recorder)
    result = recorder.postmortem(
        {"service": "api", "at": 2200.0, "window_s": 300}, now=3000.0
    )
    assert result["candidate_changes"] == []
    assert result["counts_by_kind"] == {"health": 1}


def test_secret_metadata_is_redacted_before_storage(tmp_path):
    recorder = _recorder(tmp_path)
    result = recorder.record(
        {
            "service": "api",
            "kind": "config_change",
            "summary": "rotated credentials",
            "at": 100.0,
            "metadata": {"db_password": "hunter2", "pool": 10, "tls_key": "x"},
        },
        now=100.0,
    )
    metadata = result["event"]["metadata"]
    assert metadata["db_password"] == "[redacted]"
    assert metadata["tls_key"] == "[redacted]"
    assert metadata["pool"] == 10
    stored = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert "hunter2" not in json.dumps(stored)


def test_dedupe_key_makes_retries_idempotent(tmp_path):
    recorder = _recorder(tmp_path)
    payload = {
        "service": "api",
        "kind": "deployment",
        "summary": "v2 deployed",
        "at": 100.0,
        "dedupe_key": "deploy-v2",
    }
    assert recorder.record(payload, now=100.0)["verdict"] == "ok"
    assert recorder.record(payload, now=101.0)["verdict"] == "duplicate"
    assert recorder.status()["events"] == 1


def test_events_survive_restart(tmp_path):
    recorder = _recorder(tmp_path)
    _seed(recorder)
    reloaded = _recorder(tmp_path)
    assert reloaded.status()["events"] == 4
    assert reloaded.timeline(service="api")[0]["summary"] == "v1.4.2 deployed"


def test_iso8601_timestamps(tmp_path):
    recorder = _recorder(tmp_path)
    result = recorder.record(
        {
            "service": "api",
            "kind": "alert",
            "summary": "latency alert",
            "at": "2026-12-13T14:03:00Z",
        },
        now=0.0,
    )
    assert result["verdict"] == "ok"
    assert result["event"]["at"] > 0


def test_invalid_payloads(tmp_path):
    recorder = _recorder(tmp_path)
    assert recorder.record({})["verdict"] == "invalid"
    assert (
        recorder.record({"service": "api", "kind": "banana", "summary": "x"})["verdict"]
        == "invalid"
    )
    assert (
        recorder.record(
            {
                "service": "api",
                "kind": "note",
                "summary": "x",
                "at": "not-a-time",
            }
        )["verdict"]
        == "invalid"
    )
    assert recorder.postmortem({"at": "nope"})["verdict"] == "invalid"
    assert recorder.postmortem({"window_s": "soon"})["verdict"] == "invalid"
