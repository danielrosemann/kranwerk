"""Tests for the swamp debugger bundle (idea #98)."""

from debug_bundle import build_bundle


def _bundle(**extra):
    payload = {"service": "api", **extra}
    return build_bundle(payload, now=2000.0)


def test_timeline_merges_sources_in_order():
    result = _bundle(
        logs=[{"at": 1100, "level": "info", "message": "started"}],
        events=[{"at": 1000, "kind": "deployment", "summary": "v2 deployed"}],
        metrics=[{"at": 1050, "name": "cpu", "value": 42}],
    )
    assert result["verdict"] == "clean"
    assert [e["source"] for e in result["timeline"]] == ["event", "metric", "log"]
    assert result["counts_by_source"] == {"event": 1, "metric": 1, "log": 1}
    assert result["first_error"] is None


def test_first_error_and_signature_grouping():
    result = _bundle(
        logs=[
            {"at": 1000, "level": "error", "message": "conn 123 refused"},
            {"at": 1010, "level": "error", "message": "conn 987 refused"},
            {"at": 1020, "level": "fatal", "message": "disk full"},
        ]
    )
    assert result["verdict"] == "errors_found"
    assert result["first_error"]["at"] == 1000
    top = result["error_signatures"][0]
    assert top["signature"] == "conn # refused"
    assert top["count"] == 2
    assert top["first_at"] == 1000 and top["last_at"] == 1010


def test_alert_event_counts_as_error():
    result = _bundle(events=[{"at": 1000, "kind": "alert", "summary": "p95 breached"}])
    assert result["verdict"] == "errors_found"
    assert result["first_error"]["source"] == "event"


def test_secrets_redacted_in_logs_and_config():
    result = _bundle(
        logs=[
            {
                "at": 1000,
                "level": "error",
                "message": "auth failed password=hunter2 Bearer abc.def",
            }
        ],
        config_before={"db_password": "old", "replicas": 1},
        config_after={"db_password": "new", "replicas": 3, "debug": True},
    )
    text = result["timeline"][0]["text"]
    assert "hunter2" not in text and "abc.def" not in text
    changes = result["config_changes"]
    assert changes["changed"]["db_password"] == {
        "before": "[redacted]",
        "after": "[redacted]",
    }
    assert changes["changed"]["replicas"] == {"before": 1, "after": 3}
    assert changes["added"] == {"debug": True}
    assert changes["removed"] == []


def test_metric_stats_and_gaps():
    result = _bundle(
        metrics=[
            {"at": 1000, "name": "cpu", "value": 10},
            {"at": 1100, "name": "cpu", "value": 90},
            {"at": 1200, "name": "cpu", "value": 30},
        ],
        logs=[{"at": 3000, "level": "info", "message": "back"}],
    )
    cpu = result["metrics"]["cpu"]
    assert cpu["samples"] == 3
    assert cpu["min"] == 10 and cpu["max"] == 90 and cpu["last"] == 30
    assert result["gaps"] == [{"from_at": 1200.0, "to_at": 3000.0, "silence_s": 1800.0}]


def test_malformed_items_skipped_not_fatal():
    result = _bundle(
        logs=[
            {"at": "nope", "message": "bad time"},
            {"at": 1000, "message": ""},
            "not-a-dict",
            {"at": 1000, "level": "info", "message": "ok"},
        ],
        metrics=[{"at": 1000, "name": "cpu", "value": "high"}],
    )
    assert result["verdict"] == "clean"
    assert result["skipped"] == {"logs": 3, "metrics": 1}
    assert len(result["timeline"]) == 1


def test_invalid_payloads():
    assert build_bundle(None)["verdict"] == "invalid"
    assert build_bundle({})["verdict"] == "invalid"
    assert _bundle(logs="x")["verdict"] == "invalid"
    assert _bundle(gap_threshold_s="soon")["verdict"] == "invalid"


def test_iso_timestamps_and_no_config():
    result = _bundle(
        logs=[{"at": "2026-12-15T06:00:00Z", "level": "info", "message": "hi"}]
    )
    assert result["timeline"][0]["at"] > 0
    assert result["config_changes"] is None
