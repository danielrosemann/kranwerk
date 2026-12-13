"""Tests for service discovery (idea #70)."""

from service_discovery import ServiceDiscovery


def _manager(tmp_path):
    return ServiceDiscovery(store_path=str(tmp_path / "discovery.json"))


def _manifest(manager, source="compose-a", now=1000.0):
    result = manager.discover(
        {
            "source": source,
            "services": [
                {
                    "name": "web",
                    "endpoints": [{"protocol": "https", "port": 8443, "path": "/"}],
                    "depends_on": ["api"],
                },
                {
                    "name": "api",
                    "endpoints": [{"protocol": "http", "port": 8080}],
                    "depends_on": ["db", "cache"],
                },
                {"name": "db", "endpoints": [{"protocol": "tcp", "port": 5432}]},
            ],
        },
        now=now,
    )
    assert result["verdict"] == "ok", result
    return result


def test_discover_manifest_and_graph(tmp_path):
    manager = _manager(tmp_path)
    result = _manifest(manager)
    assert result["added"] == ["api", "db", "web"]
    graph = result["graph"]
    assert graph["missing_dependencies"] == ["cache"]
    assert graph["cycles"] == []
    assert graph["start_order"] == ["db", "api", "web"]
    assert manager.resolve("api")["endpoints"][0]["port"] == 8080
    assert manager.resolve("nope")["verdict"] == "not_found"


def test_discover_validates(tmp_path):
    manager = _manager(tmp_path)
    bad = [
        {"services": []},  # no source
        {"source": "s", "services": [{"name": "Bad Name"}]},
        {"source": "s", "services": [{"name": "a", "user_id": "x"}]},
        {"source": "s", "services": [{"name": "a", "endpoints": [{"port": 0}]}]},
        {"source": "s", "services": [{"name": "a", "endpoints": [{"port": 70000}]}]},
        {
            "source": "s",
            "services": [{"name": "a", "endpoints": [{"port": 80}, {"port": 80}]}],
        },
        {"source": "s", "services": [{"name": "a", "depends_on": ["a"]}]},
        {"source": "s", "services": [{"name": "a"}, {"name": "a"}]},
        {"source": "s", "services": "nope"},
    ]
    for payload in bad:
        assert manager.discover(payload)["verdict"] == "invalid", payload
    assert manager.list_services() == []


def test_discover_compose_shape_and_labels(tmp_path):
    manager = _manager(tmp_path)
    result = manager.discover(
        {
            "source": "stack",
            "services": {
                "web": {
                    "image": "nginx",
                    "ports": ["127.0.0.1:8080:80", "5353:53/udp"],
                    "depends_on": ["db"],
                    "labels": [
                        "infra-pilot.endpoint=https://web.internal:8443/health",
                        "infra-pilot.depends-on=cache",
                        "team=core",
                    ],
                },
                "db": {"ports": ["5432"]},
            },
        },
        now=1000.0,
    )
    assert result["verdict"] == "ok", result
    web = manager.get_service("web")["service"]
    ports = {(e["protocol"], e["port"]) for e in web["endpoints"]}
    assert ports == {("tcp", 8080), ("udp", 5353), ("https", 8443)}
    assert web["depends_on"] == ["cache", "db"]
    assert web["labels"] == {"team": "core"}
    assert result["graph"]["missing_dependencies"] == ["cache"]


def test_snapshot_diff_added_removed_changed(tmp_path):
    manager = _manager(tmp_path)
    _manifest(manager)
    result = manager.discover(
        {
            "source": "compose-a",
            "services": [
                {
                    "name": "web",
                    "endpoints": [{"protocol": "https", "port": 9443, "path": "/"}],
                    "depends_on": ["api"],
                },
                {"name": "api", "depends_on": ["db"]},
                {"name": "worker", "depends_on": ["api"]},
            ],
        },
        now=2000.0,
    )
    assert result["added"] == ["worker"]
    assert result["removed"] == ["db"]
    changed = {entry["name"]: entry["changes"] for entry in result["changed"]}
    assert changed["web"]["endpoints"]["new"][0]["port"] == 9443
    assert changed["api"]["depends_on"] == {"old": ["cache", "db"], "new": ["db"]}
    assert manager.get_service("web")["service"]["first_seen_at"] == 1000.0
    assert len(manager.history()) == 2


def test_other_source_cannot_steal_service(tmp_path):
    manager = _manager(tmp_path)
    _manifest(manager)
    result = manager.discover(
        {"source": "other", "services": [{"name": "web"}]}, now=2000.0
    )
    assert result["verdict"] == "invalid"
    assert "another source" in result["reason"]


def test_cycles_reported_and_no_start_order(tmp_path):
    manager = _manager(tmp_path)
    result = manager.discover(
        {
            "source": "s",
            "services": [
                {"name": "a", "depends_on": ["b"]},
                {"name": "b", "depends_on": ["a"]},
                {"name": "lonely"},
            ],
        },
        now=1000.0,
    )
    assert result["verdict"] == "ok"
    assert result["graph"]["cycles"] == [["a", "b", "a"]]
    assert result["graph"]["start_order"] is None
    assert result["graph"]["orphans"] == ["lonely"]


def test_impact_transitive(tmp_path):
    manager = _manager(tmp_path)
    _manifest(manager)
    impact = manager.impact("db")
    assert impact["direct_dependents"] == ["api"]
    assert impact["transitive_dependents"] == ["api", "web"]
    web = manager.impact("web")
    assert web["transitive_dependencies"] == ["api", "db"]
    assert manager.impact("api")["missing_dependencies"] == ["cache"]
    assert manager.impact("nope")["verdict"] == "not_found"


def test_persistence_roundtrip(tmp_path):
    manager = _manager(tmp_path)
    _manifest(manager)
    again = _manager(tmp_path)
    assert [svc["name"] for svc in again.list_services()] == ["api", "db", "web"]
    assert again.status()["snapshots"] == 1
