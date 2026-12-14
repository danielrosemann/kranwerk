"""Tests for the force-push guardian (idea #79)."""

from force_push_guardian import ZERO_SHA, ForcePushGuardian


def _event(**overrides):
    event = {
        "repository": "danielrosemann/infra-pilot",
        "ref": "refs/heads/main",
        "before": "a" * 40,
        "after": "b" * 40,
        "forced": False,
        "commits": [{"id": "b" * 40, "verified": True}],
        "pusher": "danielrosemann",
    }
    event.update(overrides)
    return event


def _guardian(tmp_path, **kwargs):
    return ForcePushGuardian(store_path=str(tmp_path / "guardian.json"), **kwargs)


def test_normal_signed_push_to_main_is_allowed(tmp_path):
    result = _guardian(tmp_path).evaluate(_event())
    assert result["verdict"] == "allow"
    assert result["protected"] is True


def test_force_push_to_main_is_blocked(tmp_path):
    result = _guardian(tmp_path).evaluate(_event(forced=True))
    assert result["verdict"] == "block"
    assert result["findings"][0]["rule"] == "force-push-protected"


def test_force_push_to_feature_branch_only_warns(tmp_path):
    result = _guardian(tmp_path).evaluate(_event(ref="refs/heads/feat/x", forced=True))
    assert result["verdict"] == "warn"


def test_hidden_rewrite_on_main_is_blocked(tmp_path):
    result = _guardian(tmp_path).evaluate(_event(before_is_ancestor=False))
    assert result["verdict"] == "block"
    assert {f["rule"] for f in result["findings"]} == {
        "force-push-protected",
        "hidden-rewrite",
    }


def test_deleting_protected_branch_is_blocked(tmp_path):
    result = _guardian(tmp_path).evaluate(_event(deleted=True, after=ZERO_SHA))
    assert result["verdict"] == "block"


def test_unsigned_commits_warn_by_default_and_block_when_required(tmp_path):
    unsigned = _event(commits=[{"id": "b" * 40, "verified": False}])
    assert _guardian(tmp_path).evaluate(unsigned)["verdict"] == "warn"
    strict = _guardian(tmp_path, require_signed=True)
    assert strict.evaluate(unsigned)["verdict"] == "block"


def test_deployment_branch_is_protected(tmp_path):
    guardian = _guardian(tmp_path, deployment_branches=["deploy/prod"])
    result = guardian.evaluate(_event(ref="deploy/prod", forced=True))
    assert result["verdict"] == "block"


def test_invalid_event_and_history(tmp_path):
    guardian = _guardian(tmp_path)
    assert guardian.evaluate({"ref": "main"})["verdict"] == "invalid"
    assert guardian.evaluate(_event(after="not-a-sha"))["verdict"] == "invalid"
    guardian.evaluate(_event(forced=True))
    assert guardian.status()["verdicts"] == {"block": 1}
    assert guardian.history()["history"][0]["pusher"] == "danielrosemann"
