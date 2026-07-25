"""Terraform MCP server.

Exposes format, validate, plan summary and a policy check. Apply and destroy
are not tools: they are forbidden in policy and have no implementation on the
adapter. The agent reviews; the pipeline applies.
"""

from __future__ import annotations

import json
from typing import Any

from copilot.mcp_servers.common import (
    build_server,
    envelope,
    read_only_annotations,
    register_prompts,
    runtime,
    serve,
)

INSTRUCTIONS = """Terraform change review for a platform team.

Always run tf_fmt_check, tf_validate, tf_plan_summary and tf_policy_check together before recommending anything.
tf_policy_check grades the plan against the platform risk rules (world-open ingress, deletion protection removed,
high-risk resource types, destroy budget). A 'block' verdict means raise a change request; never try to apply.
Production workspaces are denied. There is no apply tool and no destroy tool.
"""


def build() -> Any:
    server = build_server("platform-ops-terraform", INSTRUCTIONS)
    rt = runtime()

    @server.tool(
        name="tf_fmt_check",
        description="Check that Terraform files are formatted (`terraform fmt -check`).",
        annotations=read_only_annotations("Terraform fmt check"),
    )
    def fmt_check(directory: str = "terraform", workspace: str = "dev") -> dict[str, Any]:
        return envelope(rt.terraform.fmt_check(directory=directory, workspace=workspace, actor="mcp-client"))

    @server.tool(
        name="tf_validate",
        description="Validate the Terraform configuration (providers/schema when available, static lint otherwise).",
        annotations=read_only_annotations("Terraform validate"),
    )
    def validate(directory: str = "terraform", workspace: str = "dev") -> dict[str, Any]:
        return envelope(rt.terraform.validate(directory=directory, workspace=workspace, actor="mcp-client"))

    @server.tool(
        name="tf_plan_summary",
        description="Summarise a Terraform plan: create/update/destroy/replace counts and the per-resource action list.",
        annotations=read_only_annotations("Terraform plan summary"),
    )
    def plan_summary(directory: str = "terraform", workspace: str = "dev") -> dict[str, Any]:
        return envelope(rt.terraform.plan_summary(directory=directory, workspace=workspace, actor="mcp-client"))

    @server.tool(
        name="tf_policy_check",
        description=(
            "Grade a Terraform plan against platform policy. Returns verdict (approve/review/block), "
            "risk and a list of findings with severity and rule id."
        ),
        annotations=read_only_annotations("Terraform policy check"),
    )
    def policy_check(directory: str = "terraform", workspace: str = "dev") -> dict[str, Any]:
        return envelope(rt.terraform.policy_check(directory=directory, workspace=workspace, actor="mcp-client"))

    @server.resource(
        "tf://policy",
        name="Terraform policy",
        description="Allowed workspaces, high-risk resource types and destroy budget.",
        mime_type="application/json",
    )
    def tf_policy() -> str:
        return json.dumps(
            {
                "mode": rt.policy.mode.value,
                "terraform": rt.policy.policy.get("terraform") or {},
                "tools": {k: v for k, v in (rt.policy.policy.get("tools") or {}).items() if k.startswith("tf_")},
                "simulate": rt.terraform.simulate,
            },
            indent=2,
        )

    register_prompts(server, names=["change_review"])
    return server


def main() -> None:
    serve(build(), transport="stdio")


if __name__ == "__main__":
    main()
