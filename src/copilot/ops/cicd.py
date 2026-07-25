"""CI/CD adapter (GitHub Actions).

Triggering a pipeline is the one place where an agent legitimately causes change
during an incident: re-running a rollback workflow is faster and safer than hand
-rolled kubectl. So the tool exists, but the blast radius is fixed by policy -
repo pattern, workflow allowlist, ref allowlist, environment denylist - and a
trigger without an approval token only ever returns the request it *would* have
sent.

The REST call uses stdlib HTTP rather than shelling out to ``gh`` so the token
never lands in a process argument list.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from copilot.logging_setup import get_logger
from copilot.models import Decision, ToolResult
from copilot.ops import simulation
from copilot.ops.runner import ToolRunner

_LOG = get_logger(__name__)

_API = "https://api.github.com"


class CicdOps(ToolRunner):
    def __post_init__(self) -> None:
        # No binary requirement: this adapter talks HTTP.
        super().__post_init__()

    @property
    def simulate(self) -> bool:
        assert self.settings is not None
        override = self.settings.simulate_override
        if override is not None:
            return override
        # Without a token there is nothing to talk to; fixtures keep the demo honest.
        return not bool(os.environ.get("GITHUB_TOKEN"))

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        token = os.environ.get("GITHUB_TOKEN", "")
        request = urllib.request.Request(
            f"{_API}{path}",
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "platform-ops-copilot",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                raw = response.read().decode("utf-8")
                return {"status": response.status, "body": json.loads(raw) if raw.strip() else {}}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"github API {exc.code} on {path}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"github API unreachable: {exc}") from exc

    def _repo(self, repo: str | None) -> str:
        return repo or os.environ.get("COPILOT_CICD_REPO", "")

    # -------------------------------------------------------------- read tools
    def list_workflows(self, repo: str | None = None, **kw: Any) -> ToolResult:
        target = self._repo(repo)

        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                return {"repo": target, "workflows": simulation.CICD_WORKFLOWS, "note": "simulated (no GITHUB_TOKEN)"}
            response = self._request("GET", f"/repos/{target}/actions/workflows")
            workflows = response["body"].get("workflows", [])
            return {
                "repo": target,
                "workflows": [
                    {"id": w.get("id"), "name": w.get("name"), "path": w.get("path"), "state": w.get("state")}
                    for w in workflows
                ],
            }

        return self.call("cicd_list_workflows", {"repo": target}, body, **kw)

    def run_status(self, repo: str | None = None, limit: int = 5, branch: str = "", **kw: Any) -> ToolResult:
        target = self._repo(repo)

        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                runs = simulation.CICD_RUNS
                if branch:
                    runs = [r for r in runs if r["head_branch"] == branch]
                failed = [r for r in runs if r.get("conclusion") == "failure"]
                return {
                    "repo": target,
                    "runs": runs[:limit],
                    "failing_runs": [r["name"] for r in failed],
                    "note": "simulated (no GITHUB_TOKEN)",
                }
            path = f"/repos/{target}/actions/runs?per_page={max(1, min(limit, 20))}"
            if branch:
                path += f"&branch={branch}"
            response = self._request("GET", path)
            runs = response["body"].get("workflow_runs", [])
            return {
                "repo": target,
                "runs": [
                    {
                        "id": r.get("id"),
                        "name": r.get("name"),
                        "head_branch": r.get("head_branch"),
                        "head_sha": (r.get("head_sha") or "")[:7],
                        "status": r.get("status"),
                        "conclusion": r.get("conclusion"),
                        "created_at": r.get("created_at"),
                        "url": r.get("html_url"),
                    }
                    for r in runs
                ],
            }

        return self.call("cicd_run_status", {"repo": target, "limit": limit, "branch": branch}, body, **kw)

    # ---------------------------------------------------------- mutating tools
    def trigger_workflow(
        self,
        workflow: str,
        repo: str | None = None,
        ref: str = "main",
        inputs: dict[str, Any] | None = None,
        environment: str = "",
        **kw: Any,
    ) -> ToolResult:
        target = self._repo(repo)
        payload_inputs = {k: str(v) for k, v in (inputs or {}).items()}

        def body(decision: Decision) -> dict[str, Any]:
            request_body = {"ref": ref, "inputs": payload_inputs}
            if decision.dry_run or self.simulate:
                return {
                    "repo": target,
                    "workflow": workflow,
                    "dispatched": False,
                    "dry_run": decision.dry_run,
                    "simulated": self.simulate,
                    "would_post": {
                        "method": "POST",
                        "path": f"/repos/{target}/actions/workflows/{workflow}/dispatches",
                        "body": request_body,
                    },
                    "note": "no dispatch sent; supply an approval token and confirm=true to execute",
                }
            response = self._request(
                "POST", f"/repos/{target}/actions/workflows/{workflow}/dispatches", request_body
            )
            return {
                "repo": target,
                "workflow": workflow,
                "ref": ref,
                "dispatched": response["status"] == 204,
                "status": response["status"],
                "inputs": payload_inputs,
            }

        return self.call(
            "cicd_trigger_workflow",
            {"repo": target, "workflow": workflow, "ref": ref, "environment": environment, "inputs": payload_inputs},
            body,
            **kw,
        )

    def rollback_release(
        self,
        service: str,
        target_revision: str,
        repo: str | None = None,
        ref: str = "main",
        environment: str = "staging",
        **kw: Any,
    ) -> ToolResult:
        target = self._repo(repo)
        inputs = {"service": service, "target_revision": target_revision, "environment": environment}

        def body(decision: Decision) -> dict[str, Any]:
            request_body = {"ref": ref, "inputs": inputs}
            if decision.dry_run or self.simulate:
                return {
                    "repo": target,
                    "workflow": "rollback.yml",
                    "dispatched": False,
                    "dry_run": decision.dry_run,
                    "simulated": self.simulate,
                    "would_post": {
                        "method": "POST",
                        "path": f"/repos/{target}/actions/workflows/rollback.yml/dispatches",
                        "body": request_body,
                    },
                    "rollback_plan": [
                        f"pin {service} to revision {target_revision}",
                        "workflow reapplies the previous image tag via the deploy job",
                        "post-deploy smoke tests gate completion",
                    ],
                }
            response = self._request("POST", f"/repos/{target}/actions/workflows/rollback.yml/dispatches", request_body)
            return {"repo": target, "dispatched": response["status"] == 204, "inputs": inputs}

        return self.call(
            "cicd_rollback_release",
            {
                "repo": target,
                "workflow": "rollback.yml",
                "ref": ref,
                "environment": environment,
                "service": service,
                "target_revision": target_revision,
            },
            body,
            **kw,
        )
