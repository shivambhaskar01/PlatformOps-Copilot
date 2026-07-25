"""CI/CD MCP server (GitHub Actions).

Listing and status are free; triggering a workflow or a rollback requires the
same approval gate as every other mutating tool. Production environments require
break_glass mode.
"""

from __future__ import annotations

import json
from typing import Any

from copilot.mcp_servers.common import (
    build_server,
    envelope,
    mutating_annotations,
    read_only_annotations,
    runtime,
    serve,
)

INSTRUCTIONS = """CI/CD operations against GitHub Actions.

Use cicd_run_status to see what is failing before proposing a re-run.
cicd_trigger_workflow and cicd_rollback_release are mutating: they require
COPILOT_MODE=guarded, an approval token, a reason referencing an INC/CHG id, and
confirm=true. Production environments additionally require break_glass mode.
Workflow names, repositories and refs are allowlisted in policy.
"""


def build() -> Any:
    server = build_server("platform-ops-cicd", INSTRUCTIONS)
    rt = runtime()

    def _kwargs(reason: str = "", approval_token: str = "", confirm: bool = False) -> dict[str, Any]:
        return {
            "actor": "mcp-client",
            "reason": reason,
            "approval_token": approval_token or None,
            "confirm": confirm,
        }

    @server.tool(
        name="cicd_list_workflows",
        description="List GitHub Actions workflows for an allowlisted repository.",
        annotations=read_only_annotations("List workflows"),
    )
    def list_workflows(repo: str = "") -> dict[str, Any]:
        return envelope(rt.cicd.list_workflows(repo=repo or None, actor="mcp-client"))

    @server.tool(
        name="cicd_run_status",
        description="Recent workflow runs with status and conclusion. Useful for spotting a failed deploy before proposing a rollback.",
        annotations=read_only_annotations("Workflow run status"),
    )
    def run_status(repo: str = "", limit: int = 5, branch: str = "") -> dict[str, Any]:
        return envelope(rt.cicd.run_status(repo=repo or None, limit=limit, branch=branch, actor="mcp-client"))

    @server.tool(
        name="cicd_trigger_workflow",
        description=(
            "Trigger a workflow_dispatch. Dry-run by default. Requires guarded mode, an approval token, "
            "a reason referencing an INC/CHG id, and confirm=true to dispatch."
        ),
        annotations=mutating_annotations("Trigger workflow", destructive=False),
    )
    def trigger_workflow(
        workflow: str,
        repo: str = "",
        ref: str = "main",
        environment: str = "",
        reason: str = "",
        approval_token: str = "",
        confirm: bool = False,
    ) -> dict[str, Any]:
        return envelope(
            rt.cicd.trigger_workflow(
                workflow=workflow,
                repo=repo or None,
                ref=ref,
                environment=environment,
                **_kwargs(reason, approval_token, confirm),
            )
        )

    @server.tool(
        name="cicd_rollback_release",
        description=(
            "Dispatch the rollback.yml workflow for a service and target revision. Dry-run by default. "
            "Requires guarded mode, an approval token, a reason referencing an INC/CHG id, and confirm=true."
        ),
        annotations=mutating_annotations("Rollback release", destructive=True),
    )
    def rollback_release(
        service: str,
        target_revision: str,
        repo: str = "",
        ref: str = "main",
        environment: str = "staging",
        reason: str = "",
        approval_token: str = "",
        confirm: bool = False,
    ) -> dict[str, Any]:
        return envelope(
            rt.cicd.rollback_release(
                service=service,
                target_revision=target_revision,
                repo=repo or None,
                ref=ref,
                environment=environment,
                **_kwargs(reason, approval_token, confirm),
            )
        )

    @server.resource(
        "cicd://policy",
        name="CI/CD policy",
        description="Allowed repositories, workflows, refs and environments.",
        mime_type="application/json",
    )
    def cicd_policy() -> str:
        return json.dumps(
            {
                "mode": rt.policy.mode.value,
                "cicd": rt.policy.policy.get("cicd") or {},
                "tools": {k: v for k, v in (rt.policy.policy.get("tools") or {}).items() if k.startswith("cicd_")},
                "simulate": rt.cicd.simulate,
            },
            indent=2,
        )

    return server


def main() -> None:
    serve(build(), transport="stdio")


if __name__ == "__main__":
    main()
