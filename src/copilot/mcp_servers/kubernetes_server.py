"""Kubernetes MCP server.

Read-only tools for evidence gathering; two mutating tools (rollout restart,
scale) that refuse unless the policy mode, approval token and confirm flag all
agree. Every response includes the policy decision so a client can show the
operator exactly why a call was allowed, dry-runned or denied.
"""

from __future__ import annotations

import json
from typing import Any

from copilot.mcp_servers.common import (
    build_server,
    envelope,
    mutating_annotations,
    read_only_annotations,
    register_prompts,
    runtime,
    serve,
)

INSTRUCTIONS = """Kubernetes operations for a platform team.

Prefer read-only tools. Start with k8s_deployment_health: it returns readiness,
crashlooping pods, OOMKilled pods and the previous healthy revision in one call.
k8s_rollout_restart and k8s_scale_deployment are mutating: they require
COPILOT_MODE=guarded, a valid approval token, a reason referencing an INC/CHG id,
and confirm=true to leave dry-run. kube-system and other denied namespaces are
unconditionally refused.
"""


def build() -> Any:
    server = build_server("platform-ops-kubernetes", INSTRUCTIONS)
    rt = runtime()

    def _kwargs(reason: str = "", approval_token: str = "", confirm: bool = False) -> dict[str, Any]:
        return {
            "actor": "mcp-client",
            "reason": reason,
            "approval_token": approval_token or None,
            "confirm": confirm,
        }

    @server.tool(
        name="k8s_get_pods",
        description="List pods in a namespace, with unhealthy count and last-state summaries.",
        annotations=read_only_annotations("List pods"),
    )
    def get_pods(namespace: str, selector: str = "") -> dict[str, Any]:
        return envelope(rt.k8s.get_pods(namespace=namespace, selector=selector, actor="mcp-client"))

    @server.tool(
        name="k8s_describe_pod",
        description="Describe a pod: status, restarts, last termination reason, related events.",
        annotations=read_only_annotations("Describe pod"),
    )
    def describe_pod(namespace: str, pod: str) -> dict[str, Any]:
        return envelope(rt.k8s.describe_pod(namespace=namespace, pod=pod, actor="mcp-client"))

    @server.tool(
        name="k8s_pod_logs",
        description="Fetch recent container logs. Defaults to --previous so the crashed container is the one returned.",
        annotations=read_only_annotations("Pod logs"),
    )
    def pod_logs(namespace: str, pod: str, lines: int = 200, previous: bool = True) -> dict[str, Any]:
        return envelope(
            rt.k8s.pod_logs(namespace=namespace, pod=pod, lines=lines, previous=previous, actor="mcp-client")
        )

    @server.tool(
        name="k8s_events",
        description="Namespace events, newest last. Warning events only by default.",
        annotations=read_only_annotations("Namespace events"),
    )
    def events(namespace: str, only_warnings: bool = True) -> dict[str, Any]:
        return envelope(rt.k8s.events(namespace=namespace, only_warnings=only_warnings, actor="mcp-client"))

    @server.tool(
        name="k8s_top_pods",
        description="Current CPU and memory usage per pod (metrics-server).",
        annotations=read_only_annotations("Pod resource usage"),
    )
    def top_pods(namespace: str) -> dict[str, Any]:
        return envelope(rt.k8s.top_pods(namespace=namespace, actor="mcp-client"))

    @server.tool(
        name="k8s_deployment_health",
        description=(
            "Composite health check for a Deployment: replica readiness, crashlooping pods, "
            "OOMKilled pods, conditions, image and previous healthy revision."
        ),
        annotations=read_only_annotations("Deployment health"),
    )
    def deployment_health(namespace: str, deployment: str) -> dict[str, Any]:
        return envelope(rt.k8s.deployment_health(namespace=namespace, deployment=deployment, actor="mcp-client"))

    @server.tool(
        name="k8s_rollout_restart",
        description=(
            "Rolling restart of a Deployment. Dry-run by default. Requires guarded mode, "
            "an approval token and a reason referencing an INC/CHG id; set confirm=true to execute."
        ),
        annotations=mutating_annotations("Rollout restart", destructive=True),
    )
    def rollout_restart(
        namespace: str, deployment: str, reason: str = "", approval_token: str = "", confirm: bool = False
    ) -> dict[str, Any]:
        return envelope(
            rt.k8s.rollout_restart(namespace=namespace, deployment=deployment, **_kwargs(reason, approval_token, confirm))
        )

    @server.tool(
        name="k8s_scale_deployment",
        description=(
            "Scale a Deployment. Replica count is clamped by policy (default 1-10). Dry-run by default; "
            "requires guarded mode, approval token, INC/CHG reason and confirm=true to execute."
        ),
        annotations=mutating_annotations("Scale deployment", destructive=True),
    )
    def scale_deployment(
        namespace: str,
        deployment: str,
        replicas: int,
        reason: str = "",
        approval_token: str = "",
        confirm: bool = False,
    ) -> dict[str, Any]:
        return envelope(
            rt.k8s.scale_deployment(
                namespace=namespace,
                deployment=deployment,
                replicas=replicas,
                **_kwargs(reason, approval_token, confirm),
            )
        )

    @server.resource(
        "k8s://policy",
        name="Kubernetes policy",
        description="Allowed and denied namespaces plus mutating-tool rules.",
        mime_type="application/json",
    )
    def k8s_policy() -> str:
        section = rt.policy.policy.get("kubernetes") or {}
        tools = {k: v for k, v in (rt.policy.policy.get("tools") or {}).items() if k.startswith("k8s_")}
        return json.dumps(
            {"mode": rt.policy.mode.value, "kubernetes": section, "tools": tools, "simulate": rt.k8s.simulate},
            indent=2,
        )

    register_prompts(server, names=["incident_triage"])
    return server


def main() -> None:
    serve(build(), transport="stdio")


if __name__ == "__main__":
    main()
