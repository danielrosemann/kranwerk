import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from telemetry_sdk import Telemetry


def test_default_off():
    t = Telemetry("infra-pilot", "test")
    assert t.event("deploy", {"containers": 3}) is False
    assert t.queue == []


def test_opt_in_filters_forbidden():
    t = Telemetry("infra-pilot", "test", opt_in=True, install_id="abc")
    assert t.event("deploy", {"containers": 3, "api_key": "x", "prompt": "hi there"})
    props = t.queue[0]["props"]
    assert props == {"containers": 3}
    assert t.queue[0]["install"] != "abc"
