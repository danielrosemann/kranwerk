import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import mission_control as mc


def setup_function():
    mc._agents.clear()


def test_heartbeat_and_fleet_totals():
    mc.heartbeat(
        {
            "agent_id": "pc-cursor",
            "host": "pc",
            "task": "fix",
            "tokens_used": 1000,
            "cost_eur": 0.5,
        },
        now=1000.0,
    )
    mc.heartbeat(
        {
            "agent_id": "vps-claude",
            "host": "vps",
            "tokens_used": 2000,
            "cost_eur": 1.25,
        },
        now=1000.0,
    )
    f = mc.fleet(now=1010.0)
    assert f["total_tokens"] == 3000 and f["total_cost_eur"] == 1.75
    assert f["attention"] == []


def test_error_loop_needs_attention():
    for i in range(3):
        r = mc.heartbeat({"agent_id": "looper", "status": "error"}, now=1000.0 + i)
    assert r["state"] == "error_loop"
    assert r["attention"] == "kill_and_rollback_recommended"


def test_error_streak_resets_on_success():
    mc.heartbeat({"agent_id": "a", "status": "error"}, now=1.0)
    r = mc.heartbeat({"agent_id": "a", "status": "coding"}, now=2.0)
    assert r["consecutive_errors"] == 0 and r["state"] == "coding"


def test_stuck_and_afk_by_heartbeat_age():
    mc.heartbeat({"agent_id": "slow", "status": "coding"}, now=0.0)
    assert mc.fleet(now=1300.0)["agents"][0]["state"] == "stuck"
    assert mc.fleet(now=2000.0)["agents"][0]["state"] == "afk"


def test_done_never_needs_attention():
    mc.heartbeat({"agent_id": "fin", "status": "done"}, now=0.0)
    f = mc.fleet(now=99999.0)
    assert f["agents"][0]["state"] == "done" and f["attention"] == []


def test_invalid_input():
    for payload in ({"agent_id": "Bad Id!"}, {"agent_id": "ok", "status": "nope"}):
        try:
            mc.heartbeat(payload)
            raise AssertionError(payload)
        except ValueError:
            pass


def test_attention_sorted_first():
    mc.heartbeat({"agent_id": "fine", "status": "coding"}, now=100.0)
    for i in range(3):
        mc.heartbeat({"agent_id": "zloop", "status": "error"}, now=100.0 + i)
    assert mc.fleet(now=110.0)["agents"][0]["agent_id"] == "zloop"
