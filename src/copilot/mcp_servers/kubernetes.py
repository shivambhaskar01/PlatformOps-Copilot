"""Kubernetes MCP server.

Six read-only tools and two mutating ones. The mutating tools accept
``reason`` and ``approval_token`` explicitly: an agent cannot escalate by
phrasing, only by presenting a token a human configured out of band. Without
``confirm=true`` they return the exact command that would run.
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

INSTRUCTIONS = """Read-only Kubernetes diagnostics plus two tightly scoped mitigations.

Start with k8s_deployment_health: it answers "is this workload healthy and why not" in one call and returns the
last healthy revision. Use k8s_pod_logs with previous=true on a crashlooped pod - the useful evidence is in the
container that died, not the one that just started.

Mutations (k8s_rollout_restart, k8s_scale_deployment) are dry-run by default and refused entirely unless the
server runs in guarded mode with an approval token. Namespaces are allowlisted; kube-system and similar are
denied unconditionally. If a call is denied, read policy.reason and report it - do not retry with different
wording.
"""


def build() -> Any:
    server = build_server("platform-ops-kubernetes", INSTRUCTIONS)
    rt = runtime()

    @server.tool(
        name="k8s_get_pods",
        description="List pods in a namespace with status, readiness, restart count and last termination reason.",
        annotations=read_only_annotations("List pods"),
    )
    def k8s_get_pods(namespace: str, selector: str = "") -> dict[str, Any]:
        return envelope(rt.k8s.get_pods(namespace=namespace, selector=selector))

    @server.tool(
        name="k8s_describe_pod",
        description="Detail for one pod: node, restarts, last state, resource usage and related events.",
        annotations=read_only_annotations("Describe pod"),
    )
    def k8s_describe_pod(namespace: str, pod: str) -> dict[str, Any]:
        return envelope(rt.k8s.describe_pod(namespace=namespace, pod=pod))

    @server.tool(
        name="k8s_pod_logs",
        description="Tail pod logs. previous=true reads the crashed container, which is where OOM evidence lives.",
        annotations=read_only_annotations("Read pod logs"),
    )
    def k8s_pod_logs(namespace: str, pod: str, lines: int = 200, previous: bool = True) -> dict[str, Any]:
        return envelope(rt.k8s.pod_logs(namespace=namespace, pod=pod, lines=lines, previous=previous))

    @server.tool(
        name="k8s_events",
        description="Namespace events, warnings first. Fastest route to scheduling, probe and OOM signals.",
        annotations=read_only_annotations("List events"),
    )
    def k8s_events(namespace: str, only_warnings: bool = True) -> dict[str, Any]:
        return envelope(rt.k8s.events(namespace=namespace, only_warnings=only_warnings))

    @server.tool(
        name="k8s_top_pods",
        description="Current CPU and memory usage per pod (requires metrics-server on a live cluster).",
        annotations=read_only_annotations("Pod resource usage"),
    )
    def k8s_top_pods(namespace: str) -> dict[str, Any]:
        return envelope(rt.k8s.top_pods(namespace=namespace))

    @server.tool(
        name="k8s_deployment_health",
        description=(
            "Deployment health in one call: replica counts, conditions, image, resource limits, crashlooping and "
            "OOMKilled pods, rollout history and the last healthy revision."
        ),
        annotations=read_only_annotations("Deployment health"),
    )
    def k8s_deployment_health(namespace: str, deployment: str) -> dict[str, Any]:
        return envelope(rt.k8s.deployment_health(namespace=namespace, deployment=deployment))

    @server.tool(
        name="k8s_rollout_restart",
        description=(
            "Restart all replicas of a deployment. MUTATING: dry-run unless confirm=true with a valid approval "
            "token and a reason citing an INC/CHG id. Take logs first - a restart destroys the crash evidence."
        ),
        annotations=mutating_annotations("Restart deployment"),
    )
    def k8s_rollout_restart(
        namespace: str, deployment: str, reason: str = "", approval_token: str = "", confirm: bool = False
    ) -> dict[str, Any]:
        return envelope(
            rt.k8s.rollout_restart(
                namespace=namespace,
                deployment=deployment,
                reason=reason,
                approval_token=approval_token or None,
                confirm=confirm,
            )
        )

    @server.tool(
        name="k8s_scale_deployment",
        description=(
            "Set replica count within the policy bounds. MUTATING: dry-run unless confirm=true with a valid "
            "approval token and a reason citing an INC/CHG id."
        ),
        annotations=mutating_annotations("Scale deployment"),
    )
    def k8s_scale_deployment(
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
                reason=reason,
                approval_token=approval_token or None,
                confirm=confirm,
            )
        )

    @server.resource(
        "k8s://policy",
        name="Kubernetes guardrails",
        description="Allowed and denied namespaces, protected workloads, replica bounds and current mode.",
        mime_type="application/json",
    )
    def k8s_policy() -> str:
        section = rt.policy.policy.get("kubernetes") or {}
        tools = {
            name: spec.get("classification")
            for name, spec in (rt.policy.policy.get("tools") or {}).items()
            if name.startswith("k8s_")
        }
        return json.dumps(
            {"mode": rt.policy.mode.value, "kubernetes": section, "tool_classification": tools}, indent=2, default=str
        )

    return server


def main() -> None:
    serve(build(), transport="stdio")


if __name__ == "__main__":
    main()
