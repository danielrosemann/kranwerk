"""Tests for alert management (idea #46)."""

from alert_management import AlertManager


def _manager(tmp_path):
    return AlertManager(store_path=str(tmp_path / "alerts.json"))


def _rule(manager, **overrides):
    payload = {
        "name": "CPU hot",
        "metric": "cpu",
        "operator": ">",
        "threshold": 90,
        "severity": "critical",
        "cooldown_s": 600,
    }
    payload.update(overrides)
    result = manager.create_rule(payload, now=1000.0)
    assert result["verdict"] == "ok", result
    return result["rule"]


def test_create_rule_validates(tmp_path):
    manager = _manager(tmp_path)
    bad = [
        {"name": "x", "metric": "cpu", "operator": ">>", "threshold": 1},
        {"name": "x", "metric": "cpu", "operator": ">", "threshold": "high"},
        {
            "name": "x",
            "metric": "cpu",
            "operator": ">",
            "threshold": 1,
            "severity": "fatal",
        },
        {
            "name": "x",
            "metric": "cpu",
            "operator": ">",
            "threshold": 1,
            "user_id": "someone-else",
        },  # mass assignment rejected
        {"metric": "cpu", "operator": ">", "threshold": 1},
    ]
    for payload in bad:
        assert manager.create_rule(payload)["verdict"] == "invalid", payload
    rule = _rule(manager)
    assert rule["version"] == 1
    assert rule["enabled"] is True
    assert rule["consecutive_samples"] == 1


def test_update_rule_versions_and_diffs(tmp_path):
    manager = _manager(tmp_path)
    rule = _rule(manager)
    same = manager.update_rule(rule["id"], {"threshold": 90}, now=1100.0)
    assert same["verdict"] == "unchanged"
    assert same["rule"]["version"] == 1
    changed = manager.update_rule(rule["id"], {"threshold": 95}, now=1200.0)
    assert changed["verdict"] == "ok"
    assert changed["rule"]["version"] == 2
    assert changed["rule"]["history"][-1]["changes"] == {
        "threshold": {"old": 90.0, "new": 95.0}
    }
    assert manager.update_rule("nope", {"threshold": 1})["verdict"] == "not_found"
    assert manager.update_rule(rule["id"], {"evil": 1})["verdict"] == "invalid"


def test_test_rule_dry_run_records_nothing(tmp_path):
    manager = _manager(tmp_path)
    rule = _rule(manager, consecutive_samples=3)
    result = manager.test_rule(
        {
            "rule_id": rule["id"],
            "samples": [
                {"value": 95, "at": 10},
                {"value": 96, "at": 20},
                {"value": 10, "at": 30},  # streak resets
                {"value": 97, "at": 40},
                {"value": 98, "at": 50},
                {"value": 99, "at": 60},
            ],
        }
    )
    assert result["would_fire"] is True
    assert result["fires"] == 1
    assert result["first_fire_at"] == 60.0
    assert manager.list_alerts() == []
    # Unsaved rule definition works too.
    unsaved = manager.test_rule(
        {
            "rule": {"name": "t", "metric": "mem", "operator": "<", "threshold": 5},
            "value": 3,
        }
    )
    assert unsaved["would_fire"] is True
    quiet = manager.test_rule({"rule_id": rule["id"], "value": 10})
    assert quiet["would_fire"] is False


def test_evaluate_groups_duplicates_and_resolves(tmp_path):
    manager = _manager(tmp_path)
    _rule(manager)
    first = manager.evaluate(
        {"service": "api", "metric": "cpu", "value": 95, "at": 2000.0}
    )
    assert first["results"][0]["state"] == "firing"
    assert first["results"][0]["duplicate"] is False
    for at in (2010.0, 2020.0):
        dup = manager.evaluate(
            {"service": "api", "metric": "cpu", "value": 97, "at": at}
        )
        assert dup["results"][0]["duplicate"] is True
    alerts = manager.list_alerts(state="firing")
    assert len(alerts) == 1
    assert alerts[0]["count"] == 3
    assert alerts[0]["duplicates_suppressed"] == 2
    resolved = manager.evaluate(
        {"service": "api", "metric": "cpu", "value": 40, "at": 2100.0}
    )
    assert resolved["results"][0]["state"] == "resolved"
    alert = manager.list_alerts()[0]
    assert alert["state"] == "resolved"
    assert alert["duration_s"] == 100.0


def test_evaluate_cooldown_after_resolve(tmp_path):
    manager = _manager(tmp_path)
    _rule(manager)  # cooldown 600 s
    manager.evaluate({"service": "api", "metric": "cpu", "value": 95, "at": 2000.0})
    manager.evaluate({"service": "api", "metric": "cpu", "value": 40, "at": 2100.0})
    again = manager.evaluate(
        {"service": "api", "metric": "cpu", "value": 99, "at": 2200.0}
    )
    assert again["results"][0]["state"] == "cooldown"
    assert len(manager.list_alerts()) == 1
    later = manager.evaluate(
        {"service": "api", "metric": "cpu", "value": 99, "at": 2800.0}
    )
    assert later["results"][0]["state"] == "firing"
    assert len(manager.list_alerts()) == 2


def test_evaluate_consecutive_samples_and_scope(tmp_path):
    manager = _manager(tmp_path)
    _rule(manager, consecutive_samples=3, service="api")
    # Other service: rule does not apply at all.
    other = manager.evaluate(
        {"service": "web", "metric": "cpu", "value": 99, "at": 2000.0}
    )
    assert other["results"] == []
    for at in (2000.0, 2010.0):
        pending = manager.evaluate(
            {"service": "api", "metric": "cpu", "value": 99, "at": at}
        )
        assert pending["results"][0]["state"] == "pending"
    firing = manager.evaluate(
        {"service": "api", "metric": "cpu", "value": 99, "at": 2020.0}
    )
    assert firing["results"][0]["state"] == "firing"
    # Disabled rules never evaluate.
    manager2 = AlertManager(store_path=str(tmp_path / "other.json"))
    _rule(manager2, enabled=False)
    assert (
        manager2.evaluate(
            {"service": "api", "metric": "cpu", "value": 99, "at": 2000.0}
        )["results"]
        == []
    )


def test_acknowledge_and_persistence(tmp_path):
    manager = _manager(tmp_path)
    _rule(manager)
    manager.evaluate({"service": "api", "metric": "cpu", "value": 95, "at": 2000.0})
    alert_id = manager.list_alerts()[0]["id"]
    assert manager.acknowledge(alert_id)["alert"]["acknowledged"] is True
    assert manager.acknowledge("nope")["verdict"] == "not_found"
    reloaded = _manager(tmp_path)
    assert reloaded.status()["rules"] == 1
    assert reloaded.list_alerts()[0]["acknowledged"] is True


def test_noise_report_flags_flapping_rule(tmp_path):
    manager = _manager(tmp_path)
    rule = _rule(manager, cooldown_s=0)
    at = 10000.0
    for _ in range(6):  # 6 fire/resolve cycles = flapping
        manager.evaluate({"service": "api", "metric": "cpu", "value": 99, "at": at})
        manager.evaluate(
            {"service": "api", "metric": "cpu", "value": 10, "at": at + 10}
        )
        at += 100
    quiet = _rule(manager, name="Disk", metric="disk")
    manager.evaluate({"service": "api", "metric": "disk", "value": 99, "at": at})
    report = manager.noise_report(window_s=86400, now=at + 100)
    by_id = {r["rule_id"]: r for r in report["rules"]}
    assert by_id[rule["id"]]["noisy"] is True
    assert by_id[rule["id"]]["resolved"] == 6
    assert by_id[quiet["id"]]["noisy"] is False
    assert report["rules"][0]["rule_id"] == rule["id"]  # noisy first


def test_evaluate_rejects_bad_samples(tmp_path):
    manager = _manager(tmp_path)
    _rule(manager)
    for payload in (
        {"service": "api", "metric": "cpu"},
        {"service": "api", "metric": "cpu", "value": "hot"},
        {"metric": "cpu", "value": 1},
        "nope",
    ):
        assert manager.evaluate(payload)["verdict"] == "invalid", payload
