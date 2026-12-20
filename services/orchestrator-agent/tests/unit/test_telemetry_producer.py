import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import telemetry_producer as tp


def test_bucket_count():
    assert tp.bucket_count(0) == "0-1"
    assert tp.bucket_count(3) == "2-5"
    assert tp.bucket_count(50) == "21-100"
    assert tp.bucket_count(500) == "100+"


def test_default_off_no_event(monkeypatch):
    monkeypatch.delenv("TELEMETRY_OPT_IN", raising=False)
    tp._client = None
    assert tp.deployment_applied(3, True) is False
