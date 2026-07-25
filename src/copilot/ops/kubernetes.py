"""Kubernetes adapter.

Read-only tools are the default surface: an agent that can look at pods, events,
logs and rollout status resolves most of an incident without touching anything.
The two mutating tools (``rollout restart``, ``scale``) exist because they are
the standard first mitigations, and both run ``--dry-run=server`` unless a human
supplies an approval token and sets ``confirm``.
"""

from __future__ import annotations

import json
from typing import Any

from copilot.logging_setup import get_logger
from copilot.models import Decision, ToolResult
from copilot.ops import simulation
from copilot.ops.runner import ToolRunner, run_command

_LOG = get_logger(__name__)


class KubernetesOps(ToolRunner):
    """kubectl-backed operations, guarded by the policy engine."""

    def __post_init__(self) -> None:
        self.required_binary = "kubectl"
        super().__post_init__()

    # ------------------------------------------------------------------ kubectl
    def _kubectl(self, args: list[str], timeout: int = 30) -> dict[str, Any]:
        import os

        argv = ["kubectl", *args]
        context = os.environ.get("COPILOT_KUBE_CONTEXT")
        if context:
            argv = ["kubectl", f"--context={context}", *args]
        result = run_command(argv, timeout=timeout)
        payload: dict[str, Any] = {
            "command": " ".join(argv),
            "exit_code": result.returncode,
            "stderr": result.stderr.strip()[:2000],
        }
        if not result.ok:
            payload["error"] = result.stderr.strip()[:500] or f"kubectl exited {result.returncode}"
            return payload
        text = result.stdout
        if "-o" in args and "json" in args:
            try:
                payload["data"] = json.loads(text or "{}")
                return payload
            except json.JSONDecodeError:
                payload["warning"] = "kubectl returned non-JSON output despite -o json"
        payload["stdout"] = text
        return payload

    # -------------------------------------------------------------- read tools
    def get_pods(self, namespace: str, selector: str = "", **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                pods = simulation.namespace(namespace)["pods"]
                if selector:
                    prefix = selector.split("=")[-1]
                    pods = [p for p in pods if p["name"].startswith(prefix)]
                unhealthy = [p for p in pods if p["status"] != "Running" or not p["ready"].startswith("1")]
                return {
                    "namespace": namespace,
                    "pod_count": len(pods),
                    "unhealthy_count": len(unhealthy),
                    "pods": pods,
                    "note": "simulated cluster (kubectl not available or COPILOT_SIMULATE=1)",
                }
            args = ["get", "pods", "-n", namespace, "-o", "json"]
            if selector:
                args += ["-l", selector]
            return self._kubectl(args)

        return self.call("k8s_get_pods", {"namespace": namespace, "selector": selector}, body, **kw)

    def describe_pod(self, namespace: str, pod: str, **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                pods = {p["name"]: p for p in simulation.namespace(namespace)["pods"]}
                if pod not in pods:
                    return {"namespace": namespace, "pod": pod, "error": "not found in simulated cluster"}
                detail = pods[pod]
                return {
                    "namespace": namespace,
                    "pod": pod,
                    "status": detail["status"],
                    "restarts": detail["restarts"],
                    "node": detail["node"],
                    "last_state": detail["last_state"],
                    "resource_usage": {"cpu": detail["cpu"], "memory": detail["memory"]},
                    "events": [e for e in simulation.namespace(namespace)["events"] if pod in e["object"]],
                }
            return self._kubectl(["describe", "pod", pod, "-n", namespace])

        return self.call("k8s_describe_pod", {"namespace": namespace, "pod": pod}, body, **kw)

    def pod_logs(self, namespace: str, pod: str, lines: int = 200, previous: bool = True, **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                logs = simulation.namespace(namespace)["logs"].get(pod)
                if logs is None:
                    return {"namespace": namespace, "pod": pod, "error": "no simulated logs for this pod"}
                tail = "\n".join(logs.splitlines()[-lines:])
                return {"namespace": namespace, "pod": pod, "previous": previous, "lines": len(tail.splitlines()), "logs": tail}
            args = ["logs", pod, "-n", namespace, f"--tail={lines}"]
            if previous:
                # The crashed container holds the useful evidence, not the new one.
                args.append("--previous")
            return self._kubectl(args)

        return self.call(
            "k8s_pod_logs", {"namespace": namespace, "pod": pod, "lines": lines, "previous": previous}, body, **kw
        )

    def events(self, namespace: str, only_warnings: bool = True, **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                items = simulation.namespace(namespace)["events"]
                if only_warnings:
                    items = [e for e in items if e["type"] == "Warning"]
                return {"namespace": namespace, "event_count": len(items), "events": items}
            args = ["get", "events", "-n", namespace, "--sort-by=.lastTimestamp"]
            if only_warnings:
                args += ["--field-selector", "type=Warning"]
            return self._kubectl(args)

        return self.call("k8s_events", {"namespace": namespace, "only_warnings": only_warnings}, body, **kw)

    def top_pods(self, namespace: str, **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                pods = simulation.namespace(namespace)["pods"]
                return {
                    "namespace": namespace,
                    "usage": [{"pod": p["name"], "cpu": p["cpu"], "memory": p["memory"]} for p in pods],
                }
            return self._kubectl(["top", "pods", "-n", namespace])

        return self.call("k8s_top_pods", {"namespace": namespace}, body, **kw)

    def deployment_health(self, namespace: str, deployment: str, **kw: Any) -> ToolResult:
        """One call that answers "is this workload healthy and why not"."""

        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                ns = simulation.namespace(namespace)
                spec = ns["deployments"].get(deployment)
                if spec is None:
                    return {"namespace": namespace, "deployment": deployment, "error": "not found in simulated cluster"}
                pods = [p for p in ns["pods"] if p["name"].startswith(deployment)]
                oom = [p["name"] for p in pods if p.get("last_state", {}).get("terminated", {}).get("reason") == "OOMKilled"]
                crashloop = [p["name"] for p in pods if p["status"] == "CrashLoopBackOff"]
                replicas = spec["replicas"]
                healthy = replicas["ready"] == replicas["desired"] and not crashloop
                findings: list[str] = []
                if crashloop:
                    findings.append(f"{len(crashloop)} pod(s) in CrashLoopBackOff")
                if oom:
                    findings.append(f"{len(oom)} pod(s) last terminated OOMKilled (exit 137)")
                if replicas["ready"] < replicas["desired"]:
                    findings.append(f"only {replicas['ready']}/{replicas['desired']} replicas ready")
                last = spec["rollout_history"][-1]
                if not last["healthy"]:
                    findings.append(f"current revision {last['revision']} ({last['image']}) never became healthy")
                return {
                    "namespace": namespace,
                    "deployment": deployment,
                    "healthy": healthy,
                    "replicas": replicas,
                    "image": spec["image"],
                    "resources": spec["resources"],
                    "conditions": spec["conditions"],
                    "crashlooping_pods": crashloop,
                    "oomkilled_pods": oom,
                    "rollout_history": spec["rollout_history"],
                    "findings": findings,
                    "previous_healthy_revision": next(
                        (r["revision"] for r in reversed(spec["rollout_history"][:-1]) if r["healthy"]), None
                    ),
                }
            rollout = self._kubectl(["rollout", "status", f"deployment/{deployment}", "-n", namespace, "--timeout=5s"])
            described = self._kubectl(["get", "deployment", deployment, "-n", namespace, "-o", "json"])
            return {"namespace": namespace, "deployment": deployment, "rollout": rollout, "deployment_json": described}

        return self.call("k8s_deployment_health", {"namespace": namespace, "deployment": deployment}, body, **kw)

    # ---------------------------------------------------------- mutating tools
    def rollout_restart(self, namespace: str, deployment: str, **kw: Any) -> ToolResult:
        def body(decision: Decision) -> dict[str, Any]:
            argv = ["rollout", "restart", f"deployment/{deployment}", "-n", namespace]
            if decision.dry_run:
                argv.append("--dry-run=server")
            if self.simulate:
                return {
                    "namespace": namespace,
                    "deployment": deployment,
                    "dry_run": decision.dry_run,
                    "would_execute": "kubectl " + " ".join(argv),
                    "effect": "rolling restart of all replicas; in-flight requests drain per terminationGracePeriodSeconds",
                    "executed": not decision.dry_run,
                }
            return self._kubectl(argv, timeout=60)

        return self.call("k8s_rollout_restart", {"namespace": namespace, "deployment": deployment}, body, **kw)

    def scale_deployment(self, namespace: str, deployment: str, replicas: int, **kw: Any) -> ToolResult:
        def body(decision: Decision) -> dict[str, Any]:
            argv = ["scale", f"deployment/{deployment}", f"--replicas={replicas}", "-n", namespace]
            if decision.dry_run:
                argv.append("--dry-run=server")
            if self.simulate:
                current = (
                    simulation.namespace(namespace)["deployments"].get(deployment, {}).get("replicas", {}).get("desired")
                )
                return {
                    "namespace": namespace,
                    "deployment": deployment,
                    "from_replicas": current,
                    "to_replicas": replicas,
                    "dry_run": decision.dry_run,
                    "would_execute": "kubectl " + " ".join(argv),
                    "executed": not decision.dry_run,
                }
            return self._kubectl(argv, timeout=60)

        return self.call(
            "k8s_scale_deployment",
            {"namespace": namespace, "deployment": deployment, "replicas": replicas},
            body,
            **kw,
        )
