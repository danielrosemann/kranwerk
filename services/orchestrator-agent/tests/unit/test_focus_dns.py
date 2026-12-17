import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import focus_dns


def test_social_blocked_at_night_allowed_by_day():
    assert (
        focus_dns.evaluate({"domain": "www.tiktok.com", "hour": 23})["verdict"]
        == "block"
    )
    assert (
        focus_dns.evaluate({"domain": "tiktok.com", "hour": 12})["verdict"] == "allow"
    )


def test_window_wraps_midnight():
    assert (
        focus_dns.evaluate({"domain": "instagram.com", "hour": 3})["verdict"] == "block"
    )
    assert (
        focus_dns.evaluate({"domain": "instagram.com", "hour": 7})["verdict"] == "allow"
    )


def test_gambling_always_blocked():
    r = focus_dns.evaluate({"domain": "stake.com", "hour": 12})
    assert r["verdict"] == "block" and r["category"] == "gambling"


def test_allowlist_wins():
    r = focus_dns.evaluate(
        {"domain": "tiktok.com", "hour": 23, "allowlist": ["tiktok.com"]}
    )
    assert r["verdict"] == "allow" and r["reason"] == "allowlist"


def test_subdomain_match_and_no_false_suffix():
    assert (
        focus_dns.evaluate({"domain": "api.stake.com", "hour": 1})["verdict"] == "block"
    )
    assert (
        focus_dns.evaluate({"domain": "notstake.com", "hour": 1})["verdict"] == "allow"
    )


def test_invalid_input():
    for payload in ({"domain": "nope", "hour": 1}, {"domain": "a.de", "hour": 24}):
        try:
            focus_dns.evaluate(payload)
            raise AssertionError(payload)
        except ValueError:
            pass


def test_render_adguard_rules():
    out = focus_dns.render_adguard({"allowlist": ["example.org"]})
    assert "||tiktok.com^" in out["rules"]
    assert "@@||example.org^" in out["rules"]
    assert "oisd" in out["rules"]


def test_status_shape():
    s = focus_dns.status()
    assert "social" in s["categories"] and "oisd" in s["blocklists"]
