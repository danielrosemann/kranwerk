"""Force-push guardian for GitOps push events (idea #79).

#79 (``force-push-guardian``): a guardian stops risky force-pushes.
Today nothing in the orchestrator looks at push events at all: the
GitOps webhook (``/webhook/gitops``) applies deployments without
checking whether the push was forced, whether the branch is a
protected or deployment branch, or whether its commits are signed.
The policy check (#9) knows ``force-push`` as a destructive action
name, but no push event ever reaches it. A history rewrite on the
deployment branch would sail straight into a deploy.

Model: evaluate one push event (GitHub-shaped: repository, ref,
before/after SHAs, ``forced``, ``deleted``, commits with a
``verified`` flag) and return a verdict:

- ``block`` — forced push or deletion on a protected/deployment
  branch, or unsigned commits there when signing is required,
- ``warn`` — forced push on an unprotected branch, unsigned
  commits on a protected branch, or a rewrite the ``forced`` flag
  hides (``before`` not an ancestor of ``after``),
- ``allow`` — nothing risky seen.

Protected branches default to ``main,master`` and deployment
branches come from the environment; both are comma-separated
branch names (``refs/heads/`` prefix optional in the event).
Every evaluation is recorded in capped, JSON-persisted history so
"who force-pushed what, when" stays answerable. Advisory only:
the verdict is returned (422 on block) for the GitOps caller to
gate on; this module never rejects a push or a deployment itself.
Wiring it into ``/webhook/gitops`` is a separate, audited step.
"""

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ENABLED = os.getenv("FORCE_PUSH_GUARDIAN_ENABLED", "false").lower() == "true"
STORE_PATH = os.getenv("FORCE_PUSH_GUARDIAN_STORE", "force_push_guardian.json")
HISTORY_LIMIT = 100
MAX_COMMITS = 250
ZERO_SHA = "0" * 40
_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")


def _branch_set(env_name: str, default: str) -> List[str]:
    raw = os.getenv(env_name, default)
    return [b.strip() for b in raw.split(",") if b.strip()]


def _flags_enabled() -> bool:
    if os.getenv("FEATURE_FLAGS_ENABLED", "false").lower() != "true":
        return ENABLED
    try:
        from feature_flags import client as _flag_client
        from feature_flags import is_enabled

        _flag_client.start()
        return is_enabled("force_push_guardian", default=False)
    except Exception:
        return False


class ForcePushGuardian:
    def __init__(
        self,
        store_path: Optional[str] = None,
        protected_branches: Optional[List[str]] = None,
        deployment_branches: Optional[List[str]] = None,
        require_signed: Optional[bool] = None,
    ) -> None:
        self._store_path = store_path or STORE_PATH
        self._protected = (
            protected_branches
            if protected_branches is not None
            else _branch_set("FORCE_PUSH_PROTECTED_BRANCHES", "main,master")
        )
        self._deployment = (
            deployment_branches
            if deployment_branches is not None
            else _branch_set("FORCE_PUSH_DEPLOYMENT_BRANCHES", "")
        )
        self._require_signed = (
            require_signed
            if require_signed is not None
            else os.getenv("FORCE_PUSH_REQUIRE_SIGNED", "false").lower() == "true"
        )
        self._history: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self._store_path, encoding="utf-8") as fh:
                self._history = json.load(fh).get("history", [])
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        tmp = self._store_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"history": self._history}, fh)
            os.replace(tmp, self._store_path)
        except OSError:
            logger.warning("force_push_guardian: could not persist", exc_info=True)

    @staticmethod
    def _branch(ref: Any) -> Optional[str]:
        if not isinstance(ref, str) or not ref.strip():
            return None
        ref = ref.strip()
        return ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref

    def evaluate(self, event: Dict[str, Any]) -> Dict[str, Any]:
        repo = event.get("repository")
        branch = self._branch(event.get("ref"))
        before, after = event.get("before"), event.get("after")
        commits = event.get("commits", [])
        if not isinstance(repo, str) or not repo.strip() or branch is None:
            return {"verdict": "invalid", "reason": "repository and ref required."}
        for label, sha in (("before", before), ("after", after)):
            if sha is not None and not (
                isinstance(sha, str) and _SHA_RE.match(sha.lower())
            ):
                return {"verdict": "invalid", "reason": f"{label} is not a SHA."}
        if not isinstance(commits, list) or len(commits) > MAX_COMMITS:
            return {"verdict": "invalid", "reason": "commits must be a bounded list."}

        protected = branch in self._protected or branch in self._deployment
        deleted = bool(event.get("deleted")) or after == ZERO_SHA
        created = bool(event.get("created")) or before == ZERO_SHA
        forced = bool(event.get("forced"))
        # A rewrite the forced flag hides: before exists but is not an
        # ancestor of after, so history was replaced either way.
        hidden_rewrite = (
            not forced
            and not created
            and not deleted
            and event.get("before_is_ancestor") is False
        )
        unsigned = [
            str(c.get("id", "?"))[:12]
            for c in commits
            if isinstance(c, dict) and c.get("verified") is not True
        ]

        findings: List[Dict[str, str]] = []

        def add(severity: str, rule: str, reason: str) -> None:
            findings.append({"severity": severity, "rule": rule, "reason": reason})

        if deleted and protected:
            add("block", "protected-branch-deleted", f"{branch} is protected.")
        if (forced or hidden_rewrite) and protected and not deleted:
            add(
                "block",
                "force-push-protected",
                f"History rewrite on protected branch {branch}.",
            )
        if (forced or hidden_rewrite) and not protected and not deleted:
            add(
                "warn",
                "force-push-unprotected",
                f"History rewrite on {branch}; recorded, not blocked.",
            )
        if hidden_rewrite:
            add(
                "warn",
                "hidden-rewrite",
                "before is not an ancestor of after although forced=false.",
            )
        if unsigned and protected and not deleted:
            add(
                "block" if self._require_signed else "warn",
                "unsigned-commits",
                f"{len(unsigned)} unsigned commit(s) on {branch}: "
                + ", ".join(unsigned[:5]),
            )

        verdict = (
            "block"
            if any(f["severity"] == "block" for f in findings)
            else "warn" if findings else "allow"
        )
        result = {
            "verdict": verdict,
            "repository": repo,
            "branch": branch,
            "protected": protected,
            "forced": forced,
            "deleted": deleted,
            "findings": findings,
        }
        self._history.append(
            {
                **result,
                "before": before,
                "after": after,
                "pusher": event.get("pusher"),
                "at": int(time.time()),
            }
        )
        self._history = self._history[-HISTORY_LIMIT:]
        self._save()
        return result

    def status(self) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for entry in self._history:
            counts[entry["verdict"]] = counts.get(entry["verdict"], 0) + 1
        return {
            "protected_branches": self._protected,
            "deployment_branches": self._deployment,
            "require_signed": self._require_signed,
            "evaluations": len(self._history),
            "verdicts": dict(sorted(counts.items())),
        }

    def history(self) -> Dict[str, Any]:
        return {"history": list(reversed(self._history))}


guardian = ForcePushGuardian()


# --- HTTP handlers ----------------------------------------------------------


async def _json_body(request) -> Optional[Dict[str, Any]]:  # type: ignore[no-untyped-def]
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def guardian_status(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "force-push-guardian disabled"}, status=404)
    return web.json_response(guardian.status())


async def guardian_evaluate(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "force-push-guardian disabled"}, status=404)
    body = await _json_body(request)
    if body is None:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    result = guardian.evaluate(body)
    status = {"invalid": 400, "block": 422}.get(result["verdict"], 200)
    return web.json_response(result, status=status)


async def guardian_history(request) -> Any:  # type: ignore[no-untyped-def]
    from aiohttp import web

    if not _flags_enabled():
        return web.json_response({"error": "force-push-guardian disabled"}, status=404)
    return web.json_response(guardian.history())
