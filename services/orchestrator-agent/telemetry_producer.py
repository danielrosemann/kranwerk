"""First real telemetry producer for infra-pilot.

Opt-in only via TELEMETRY_OPT_IN=1 and TELEMETRY_ENDPOINT.
Emits aggregate buckets, never names, paths or content.
"""

import os

from telemetry_sdk import Telemetry

_client = None


def client():
    global _client
    if _client is None:
        _client = Telemetry(
            "infra-pilot",
            os.environ.get("INFRA_PILOT_VERSION", "dev"),
            endpoint=os.environ.get("TELEMETRY_ENDPOINT", ""),
            opt_in=os.environ.get("TELEMETRY_OPT_IN") == "1",
            install_id=os.environ.get("TELEMETRY_INSTALL_ID", ""),
        )
    return _client


def bucket_count(n):
    if n <= 1:
        return "0-1"
    if n <= 5:
        return "2-5"
    if n <= 20:
        return "6-20"
    if n <= 100:
        return "21-100"
    return "100+"


def deployment_applied(container_count, success):
    t = client()
    sent = t.event(
        "deployment_applied",
        {"containers_bucket": bucket_count(container_count), "success": bool(success)},
    )
    if sent:
        try:
            t.flush()
        except Exception:
            pass
    return sent
