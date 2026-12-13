"""Service discovery (idea #70, ``portalgun-service-discovery``).

Nothing in the orchestrator knows which services exist, where they
listen, or what depends on what: there is no registry, no label
parsing and no dependency graph anywhere (``depends_on`` appears
only in an Alembic migration). Endpoints live in compose files and
people's heads, so "what breaks if ``db`` moves?" is unanswerable.

This module is the missing registry, following the campaign pattern
(JSON store, feature flag, default off, advisory only):

* discovery from manifests — a source posts either an explicit
  manifest (``services: [{name, endpoints, depends_on, labels}]``)
  or a compose-shaped mapping (``services: {web: {ports,
  depends_on, labels}}``); compose ``ports`` strings and the labels
  ``infra-pilot.endpoint`` / ``infra-pilot.depends-on`` are parsed,
  unknown fields are rejected instead of mass-assigned,
* validated entries — slug names, ports 1-65535, known protocols,
  no duplicate endpoints, no self-dependency; dependency cycles
  are accepted as discovered reality but reported, never hidden,
* snapshot diffs — every discovery replaces that source's services
  and records what was added, removed or changed (endpoints and
  dependencies spelled out), capped history,
* a dependency graph — nodes, edges, missing dependencies (declared
  but never discovered), orphans, cycles, a topological start
  order when acyclic, and transitive impact ("who depends on X,
  directly or through a chain") plus transitive dependencies.

It never probes the network and never routes traffic: endpoints
are as declared by the source, liveness stays with health checks
(#5) and the deployment state machine (#56). Wiring discovery to
the Docker/compose runtime as an automatic source is a separate,
explicit step.
"""

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

ENABLED = os.getenv("SERVICE_DISCOVERY_ENABLED", "false").lower() == "true"

PROTOCOLS = {"tcp", "udp", "http", "https", "grpc"}
SERVICE_FIELDS = {"name", "endpoints", "depends_on", "labels"}
ENDPOINT_FIELDS = {"protocol", "host", "port", "path"}
COMPOSE_FIELDS = {"ports", "depends_on", "labels", "image", "container_name"}
MAX_SERVICES = 1000
MAX_ENDPOINTS = 32
MAX_HISTORY = 50
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("service_discovery", default=False)
    except Exception:
        return False


def _valid_name(value: Any) -> bool:
    return isinstance(value, str) and bool(_NAME_RE.match(value.strip()))


def _validate_endpoint(raw: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(raw, dict):
        return None, "Each endpoint must be an object."
    unknown = sorted(set(raw) - ENDPOINT_FIELDS)
    if unknown:
        return None, f"Unknown endpoint field(s): {', '.join(unknown)}."
    protocol = str(raw.get("protocol") or "tcp").strip().lower()
    if protocol not in PROTOCOLS:
        return None, f"protocol must be one of {sorted(PROTOCOLS)}."
    port = raw.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return None, "endpoint port must be an integer in 1..65535."
    host = str(raw.get("host") or "").strip()[:255]
    path = str(raw.get("path") or "").strip()[:255]
    if path and not path.startswith("/"):
        return None, "endpoint path must start with '/'."
    return {"protocol": protocol, "host": host, "port": port, "path": path}, ""


def _validate_dependencies(raw: Any, own_name: str) -> Tuple[Optional[List[str]], str]:
    if raw is None:
        return [], ""
    if not isinstance(raw, list):
        return None, "depends_on must be a list of service names."
    deps: List[str] = []
    for item in raw:
        name = item.get("service") if isinstance(item, dict) else item
        if not _valid_name(name):
            return None, f"Invalid dependency name: {name!r}."
        name = str(name).strip()
        if name == own_name:
            return None, f"Service '{own_name}' cannot depend on itself."
        if name not in deps:
            deps.append(name)
    return sorted(deps), ""


def _validate_service(raw: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(raw, dict):
        return None, "Each service must be an object."
    unknown = sorted(set(raw) - SERVICE_FIELDS)
    if unknown:
        return None, f"Unknown service field(s): {', '.join(unknown)}."
    if not _valid_name(raw.get("name")):
        return None, f"Invalid service name: {raw.get('name')!r}."
    name = str(raw["name"]).strip()
    raw_endpoints = raw.get("endpoints") or []
    if not isinstance(raw_endpoints, list) or len(raw_endpoints) > MAX_ENDPOINTS:
        return None, f"endpoints must be a list of at most {MAX_ENDPOINTS}."
    endpoints: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str, int, str]] = set()
    for item in raw_endpoints:
        endpoint, reason = _validate_endpoint(item)
        if endpoint is None:
            return None, f"{name}: {reason}"
        key = (
            endpoint["protocol"],
            endpoint["host"],
            endpoint["port"],
            endpoint["path"],
        )
        if key in seen:
            return None, f"{name}: duplicate endpoint {key}."
        seen.add(key)
        endpoints.append(endpoint)
    deps, reason = _validate_dependencies(raw.get("depends_on"), name)
    if deps is None:
        return None, f"{name}: {reason}"
    labels = raw.get("labels") or {}
    if not isinstance(labels, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in labels.items()
    ):
        return None, f"{name}: labels must be a string-to-string object."
    return {
        "name": name,
        "endpoints": sorted(
            endpoints, key=lambda e: (e["protocol"], e["host"], e["port"], e["path"])
        ),
        "depends_on": deps,
        "labels": dict(sorted(labels.items())),
    }, ""


def _parse_compose(name: str, raw: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """Turn one compose-shaped service mapping into a manifest entry."""
    if not isinstance(raw, dict):
        return None, f"{name}: compose service must be an object."
    unknown = sorted(set(raw) - COMPOSE_FIELDS)
    if unknown:
        return None, f"{name}: unknown compose field(s): {', '.join(unknown)}."
    labels: Dict[str, str] = {}
    raw_labels = raw.get("labels") or {}
    if isinstance(raw_labels, list):
        for item in raw_labels:
            if isinstance(item, str) and "=" in item:
                key, value = item.split("=", 1)
                labels[key.strip()] = value.strip()
    elif isinstance(raw_labels, dict):
        labels = {str(k): str(v) for k, v in raw_labels.items()}
    else:
        return None, f"{name}: labels must be a list or object."

    endpoints: List[Dict[str, Any]] = []
    for item in raw.get("ports") or []:
        # "8080:80", "127.0.0.1:8080:80", "80", optionally "/udp".
        text = str(item).strip()
        protocol = "tcp"
        if "/" in text:
            text, protocol = text.rsplit("/", 1)
            protocol = protocol.lower()
        parts = text.split(":")
        try:
            port = int(parts[-2]) if len(parts) >= 2 else int(parts[0])
        except ValueError:
            return None, f"{name}: unparseable port mapping {item!r}."
        host = parts[0] if len(parts) == 3 else ""
        endpoints.append({"protocol": protocol, "host": host, "port": port, "path": ""})
    # Explicit discovery labels win over / extend the port mappings.
    for item in labels.pop("infra-pilot.endpoint", "").split(","):
        item = item.strip()
        if not item:
            continue
        match = re.match(r"^(?:(\w+)://)?([^:/]*)(?::(\d+))?(/\S*)?$", item)
        if not match or not match.group(3):
            return None, f"{name}: unparseable infra-pilot.endpoint {item!r}."
        endpoints.append(
            {
                "protocol": (match.group(1) or "tcp").lower(),
                "host": match.group(2) or "",
                "port": int(match.group(3)),
                "path": match.group(4) or "",
            }
        )
    depends = list(raw.get("depends_on") or [])
    depends += [
        part.strip()
        for part in labels.pop("infra-pilot.depends-on", "").split(",")
        if part.strip()
    ]
    return _validate_service(
        {
            "name": name,
            "endpoints": endpoints,
            "depends_on": depends,
            "labels": labels,
        }
    )


class ServiceDiscovery:
    """Validated service registry with snapshot diffs and a graph."""

    def __init__(self, store_path: Optional[str] = None) -> None:
        self._store_path = store_path
        data = self._load()
        self._services: Dict[str, Dict[str, Any]] = data.get("services", {})
        self._history: List[Dict[str, Any]] = data.get("history", [])

    # -- storage -----------------------------------------------------

    def _path(self) -> str:
        return self._store_path or os.getenv(
            "SERVICE_DISCOVERY_STORE",
            os.path.join(os.path.dirname(__file__), "service_discovery.json"),
        )

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self._path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return {
                    "services": (
                        data.get("services")
                        if isinstance(data.get("services"), dict)
                        else {}
                    ),
                    "history": (
                        data.get("history")
                        if isinstance(data.get("history"), list)
                        else []
                    ),
                }
        except (OSError, ValueError):
            pass
        return {"services": {}, "history": []}

    def _save(self) -> None:
        path = self._path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"services": self._services, "history": self._history}, fh)
        os.replace(tmp, path)

    # -- discovery -----------------------------------------------------

    def discover(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        """Replace one source's services; record and return the diff."""
        if not isinstance(payload, dict):
            return {"verdict": "invalid", "reason": "Body must be an object."}
        unknown = sorted(set(payload) - {"source", "services"})
        if unknown:
            return {
                "verdict": "invalid",
                "reason": f"Unknown field(s): {', '.join(unknown)}.",
            }
        source = str(payload.get("source") or "").strip()[:120]
        if not source:
            return {"verdict": "invalid", "reason": "Needs a source name."}
        raw_services = payload.get("services")
        entries: List[Dict[str, Any]] = []
        if isinstance(raw_services, dict):  # compose-shaped
            items = sorted(raw_services.items())
            for name, raw in items:
                entry, reason = _parse_compose(str(name), raw)
                if entry is None:
                    return {"verdict": "invalid", "reason": reason}
                entries.append(entry)
        elif isinstance(raw_services, list):  # explicit manifest
            for raw in raw_services:
                entry, reason = _validate_service(raw)
                if entry is None:
                    return {"verdict": "invalid", "reason": reason}
                entries.append(entry)
        else:
            return {
                "verdict": "invalid",
                "reason": "services must be a manifest list or compose mapping.",
            }
        names = [entry["name"] for entry in entries]
        if len(set(names)) != len(names):
            return {"verdict": "invalid", "reason": "Duplicate service names."}
        others = {
            name: svc for name, svc in self._services.items() if svc["source"] != source
        }
        clash = sorted(set(names) & set(others))
        if clash:
            return {
                "verdict": "invalid",
                "reason": f"Already registered by another source: {', '.join(clash)}.",
            }
        if len(others) + len(entries) > MAX_SERVICES:
            return {
                "verdict": "invalid",
                "reason": f"Service cap ({MAX_SERVICES}) reached.",
            }

        now = time.time() if now is None else now
        before = {
            name: svc for name, svc in self._services.items() if svc["source"] == source
        }
        added = sorted(set(names) - set(before))
        removed = sorted(set(before) - set(names))
        changed = []
        for entry in entries:
            old = before.get(entry["name"])
            if old is None:
                continue
            diff = {
                field: {"old": old[field], "new": entry[field]}
                for field in ("endpoints", "depends_on", "labels")
                if old[field] != entry[field]
            }
            if diff:
                changed.append({"name": entry["name"], "changes": diff})

        self._services = dict(others)
        for entry in entries:
            old = before.get(entry["name"], {})
            self._services[entry["name"]] = {
                **entry,
                "source": source,
                "first_seen_at": old.get("first_seen_at", now),
                "last_seen_at": now,
            }
        snapshot = {
            "source": source,
            "at": now,
            "added": added,
            "removed": removed,
            "changed": changed,
            "services": sorted(names),
        }
        self._history = (self._history + [snapshot])[-MAX_HISTORY:]
        self._save()
        return {
            "verdict": "ok",
            "source": source,
            "added": added,
            "removed": removed,
            "changed": changed,
            "graph": self.graph(),
            "note": "Endpoints are as declared; nothing was probed.",
        }

    # -- queries -------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        graph = self.graph()
        return {
            "services": len(self._services),
            "sources": sorted({svc["source"] for svc in self._services.values()}),
            "missing_dependencies": graph["missing_dependencies"],
            "cycles": graph["cycles"],
            "snapshots": len(self._history),
        }

    def list_services(self) -> List[Dict[str, Any]]:
        return [self._services[name] for name in sorted(self._services)]

    def get_service(self, name: str) -> Dict[str, Any]:
        service = self._services.get(name)
        if service is None:
            return {"verdict": "not_found", "reason": "No such service."}
        return {"verdict": "ok", "service": service}

    def resolve(self, name: str) -> Dict[str, Any]:
        """Declared endpoints for a service, ready for a caller."""
        service = self._services.get(name)
        if service is None:
            return {"verdict": "not_found", "reason": "No such service."}
        return {
            "verdict": "ok",
            "service": name,
            "endpoints": service["endpoints"],
            "source": service["source"],
            "last_seen_at": service["last_seen_at"],
            "note": "As declared by the source; liveness is not checked here.",
        }

    def _cycles(self) -> List[List[str]]:
        cycles: List[List[str]] = []
        state: Dict[str, int] = {}  # 0 unvisited, 1 in stack, 2 done
        stack: List[str] = []

        def visit(node: str) -> None:
            state[node] = 1
            stack.append(node)
            for dep in self._services[node]["depends_on"]:
                if dep not in self._services:
                    continue
                if state.get(dep, 0) == 1:
                    cycles.append(stack[stack.index(dep) :] + [dep])
                elif state.get(dep, 0) == 0:
                    visit(dep)
            stack.pop()
            state[node] = 2

        for name in sorted(self._services):
            if state.get(name, 0) == 0:
                visit(name)
        return cycles

    def _start_order(self) -> Optional[List[str]]:
        """Dependencies first; None when the graph has a cycle."""
        order: List[str] = []
        state: Dict[str, int] = {}

        def visit(node: str) -> bool:
            state[node] = 1
            for dep in self._services[node]["depends_on"]:
                if dep not in self._services:
                    continue
                if state.get(dep, 0) == 1:
                    return False
                if state.get(dep, 0) == 0 and not visit(dep):
                    return False
            state[node] = 2
            order.append(node)
            return True

        for name in sorted(self._services):
            if state.get(name, 0) == 0 and not visit(name):
                return None
        return order

    def graph(self) -> Dict[str, Any]:
        edges = [
            {"from": name, "to": dep}
            for name in sorted(self._services)
            for dep in self._services[name]["depends_on"]
        ]
        missing = sorted(
            {edge["to"] for edge in edges if edge["to"] not in self._services}
        )
        depended_on = {edge["to"] for edge in edges}
        orphans = sorted(
            name
            for name, svc in self._services.items()
            if not svc["depends_on"] and name not in depended_on
        )
        return {
            "nodes": sorted(self._services),
            "edges": edges,
            "missing_dependencies": missing,
            "orphans": orphans,
            "cycles": self._cycles(),
            "start_order": self._start_order(),
        }

    def impact(self, name: str) -> Dict[str, Any]:
        """Who is affected if ``name`` moves or dies; what it needs."""
        if name not in self._services:
            return {"verdict": "not_found", "reason": "No such service."}
        dependents: Dict[str, List[str]] = {n: [] for n in self._services}
        for svc_name, svc in self._services.items():
            for dep in svc["depends_on"]:
                if dep in dependents:
                    dependents[dep].append(svc_name)

        def walk(start: str, neighbours: Dict[str, List[str]]) -> List[str]:
            seen: Set[str] = set()
            queue = list(neighbours.get(start, []))
            while queue:
                node = queue.pop()
                if node in seen or node == start:
                    continue
                seen.add(node)
                queue.extend(neighbours.get(node, []))
            return sorted(seen)

        needs = {
            n: [d for d in svc["depends_on"] if d in self._services]
            for n, svc in self._services.items()
        }
        return {
            "verdict": "ok",
            "service": name,
            "direct_dependents": sorted(dependents[name]),
            "transitive_dependents": walk(name, dependents),
            "direct_dependencies": self._services[name]["depends_on"],
            "transitive_dependencies": walk(name, needs),
            "missing_dependencies": [
                d for d in self._services[name]["depends_on"] if d not in self._services
            ],
        }

    def history(self) -> List[Dict[str, Any]]:
        return list(self._history)


manager = ServiceDiscovery()


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _disabled() -> Any:
    from aiohttp import web

    return web.json_response({"error": "service-discovery disabled"}, status=404)


def _respond(result: Dict[str, Any], ok_status: int = 200) -> Any:
    from aiohttp import web

    status = ok_status
    if result["verdict"] == "invalid":
        status = 400
    elif result["verdict"] == "not_found":
        status = 404
    return web.json_response(result, status=status)


async def discovery_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(manager.status())


async def discovery_discover(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    body = await _json_body(request)
    if body is None:
        from aiohttp import web

        return web.json_response({"error": "invalid JSON body"}, status=400)
    return _respond(manager.discover(body))


async def discovery_services(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    services = manager.list_services()
    return web.json_response({"services": services, "count": len(services)})


async def discovery_service(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    return _respond(manager.get_service(request.match_info["name"]))


async def discovery_resolve(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    return _respond(manager.resolve(request.match_info["name"]))


async def discovery_graph(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    return web.json_response(manager.graph())


async def discovery_impact(request) -> Any:  # type: ignore[no-untyped-def]
    if not _flags_enabled():
        return _disabled()
    return _respond(manager.impact(request.match_info["name"]))


async def discovery_history(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return _disabled()
    history = manager.history()
    return web.json_response({"snapshots": history, "count": len(history)})
