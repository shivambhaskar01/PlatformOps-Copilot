"""Terraform adapter: format, validate, plan summary, policy check.

``apply`` and ``destroy`` are classified ``forbidden`` in policy and have no
implementation here at all - not a flag to flip, not a code path to reach. An
agent's job on infrastructure change is to summarise the plan and judge it
against standards; the pipeline owns application.

The policy check is a plain-JSON evaluator over ``terraform show -json`` output,
so the same function grades a real plan and the bundled fixture.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from copilot.config import load_policy
from copilot.logging_setup import get_logger
from copilot.models import Decision, ToolResult
from copilot.ops import simulation
from copilot.ops.runner import ToolRunner, run_command

_LOG = get_logger(__name__)

_ACTION_LABELS = {
    ("create",): "create",
    ("update",): "update",
    ("delete",): "destroy",
    ("delete", "create"): "replace",
    ("create", "delete"): "replace",
    ("no-op",): "no-op",
    ("read",): "read",
}


def summarise_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Reduce a plan JSON document to counts plus a per-resource action list."""
    counts = {"create": 0, "update": 0, "destroy": 0, "replace": 0, "no-op": 0, "read": 0}
    changes: list[dict[str, Any]] = []
    for change in plan.get("resource_changes", []) or []:
        actions = tuple(change.get("change", {}).get("actions", []) or [])
        label = _ACTION_LABELS.get(actions, "+".join(actions) or "unknown")
        counts[label] = counts.get(label, 0) + 1
        changes.append(
            {
                "address": change.get("address", "?"),
                "type": change.get("type", "?"),
                "action": label,
            }
        )
    counts["total_changing"] = counts["create"] + counts["update"] + counts["destroy"] + counts["replace"]
    return {
        "terraform_version": plan.get("terraform_version", "unknown"),
        "counts": counts,
        "changes": changes,
    }


def evaluate_plan(plan: dict[str, Any], policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """Grade a plan against ``config/policy.yaml`` -> findings + verdict."""
    policy = policy if policy is not None else load_policy()
    section = policy.get("terraform") or {}
    high_risk = {t.lower() for t in section.get("high_risk_resource_types") or []}
    max_destroy = int(section.get("max_destroy_count", 0))

    findings: list[dict[str, Any]] = []
    destroy_count = 0
    for change in plan.get("resource_changes", []) or []:
        actions = tuple(change.get("change", {}).get("actions", []) or [])
        label = _ACTION_LABELS.get(actions, "+".join(actions))
        rtype = str(change.get("type", "")).lower()
        address = change.get("address", "?")
        after = (change.get("change") or {}).get("after") or {}
        before = (change.get("change") or {}).get("before") or {}

        if label in {"destroy", "replace"}:
            destroy_count += 1
            findings.append(
                {
                    "severity": "high",
                    "rule": "irreversible_change",
                    "address": address,
                    "detail": f"{label} of {rtype} destroys the existing resource; data loss risk unless a snapshot exists",
                }
            )
        if rtype in high_risk and label != "no-op":
            findings.append(
                {
                    "severity": "high" if label in {"destroy", "replace"} else "medium",
                    "rule": "high_risk_resource_type",
                    "address": address,
                    "detail": f"{rtype} is on the platform high-risk list; requires a change record and a named reviewer",
                }
            )
        # Concrete misconfigurations worth failing a review over.
        cidrs = after.get("cidr_blocks") or []
        if isinstance(cidrs, list) and "0.0.0.0/0" in cidrs:
            findings.append(
                {
                    "severity": "critical",
                    "rule": "world_open_ingress",
                    "address": address,
                    "detail": f"opens 0.0.0.0/0 on ports {after.get('from_port')}-{after.get('to_port')}; "
                    "database and admin ports must never be world reachable",
                }
            )
        if before.get("deletion_protection") is True and after.get("deletion_protection") is False:
            findings.append(
                {
                    "severity": "critical",
                    "rule": "deletion_protection_removed",
                    "address": address,
                    "detail": "deletion_protection is being disabled on a stateful resource",
                }
            )
        if str(after.get("publicly_accessible")) == "True":
            findings.append(
                {
                    "severity": "critical",
                    "rule": "public_database",
                    "address": address,
                    "detail": "resource would become publicly accessible",
                }
            )

    if destroy_count > max_destroy:
        findings.append(
            {
                "severity": "high",
                "rule": "destroy_budget_exceeded",
                "address": "(plan)",
                "detail": f"{destroy_count} destructive change(s) exceed the agent budget of {max_destroy}",
            }
        )

    severities = [f["severity"] for f in findings]
    if "critical" in severities:
        verdict, risk = "block", "critical"
    elif severities.count("high") > 0:
        verdict, risk = "block", "high"
    elif severities:
        verdict, risk = "review", "medium"
    else:
        verdict, risk = "approve", "low"

    return {
        "verdict": verdict,
        "risk": risk,
        "finding_count": len(findings),
        "findings": findings,
        "destructive_changes": destroy_count,
    }


class TerraformOps(ToolRunner):
    def __post_init__(self) -> None:
        self.required_binary = "terraform"
        super().__post_init__()

    def _resolve_dir(self, directory: str) -> Path:
        assert self.settings is not None
        path = Path(directory)
        resolved = (path if path.is_absolute() else self.settings.root / path).resolve()
        root = self.settings.root.resolve()
        if root not in resolved.parents and resolved != root:
            raise ValueError(f"directory {directory!r} escapes the repository root")
        return resolved

    def _terraform(self, directory: str, args: list[str], timeout: int = 120) -> dict[str, Any]:
        workdir = self._resolve_dir(directory)
        argv = ["terraform", f"-chdir={workdir}", *args]
        result = run_command(argv, timeout=timeout)
        return {
            "command": " ".join(argv),
            "exit_code": result.returncode,
            "stdout": result.stdout[:8000],
            "stderr": result.stderr[:2000],
        }

    # -------------------------------------------------------------- read tools
    def fmt_check(self, directory: str = "terraform", workspace: str = "dev", **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                return {
                    "directory": directory,
                    "formatted": True,
                    "files_checked": _count_tf_files(self._resolve_dir(directory)),
                    "note": "simulated (terraform binary not available)",
                }
            out = self._terraform(directory, ["fmt", "-check", "-recursive", "-no-color"])
            out["formatted"] = out["exit_code"] == 0
            out["unformatted_files"] = [line for line in out.get("stdout", "").splitlines() if line.strip()]
            return out

        return self.call("tf_fmt_check", {"directory": directory, "workspace": workspace}, body, **kw)

    def validate(self, directory: str = "terraform", workspace: str = "dev", **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            if self.simulate:
                path = self._resolve_dir(directory)
                issues = _static_lint(path)
                return {
                    "directory": directory,
                    "valid": not issues,
                    "diagnostics": issues,
                    "note": "simulated: static checks only, no provider schema validation",
                }
            out = self._terraform(directory, ["validate", "-json", "-no-color"])
            try:
                parsed = json.loads(out.get("stdout") or "{}")
                out["valid"] = bool(parsed.get("valid"))
                out["diagnostics"] = parsed.get("diagnostics", [])
                out.pop("stdout", None)
            except json.JSONDecodeError:
                out["valid"] = out["exit_code"] == 0
            return out

        return self.call("tf_validate", {"directory": directory, "workspace": workspace}, body, **kw)

    def plan_summary(self, directory: str = "terraform", workspace: str = "dev", **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            plan = self._load_plan(directory)
            summary = summarise_plan(plan)
            summary["workspace"] = workspace
            summary["source"] = "fixture" if self.simulate else "terraform plan"
            return summary

        return self.call("tf_plan_summary", {"directory": directory, "workspace": workspace}, body, **kw)

    def policy_check(self, directory: str = "terraform", workspace: str = "dev", **kw: Any) -> ToolResult:
        def body(_: Decision) -> dict[str, Any]:
            assert self.policy is not None
            plan = self._load_plan(directory)
            report = evaluate_plan(plan, self.policy.policy)
            report["workspace"] = workspace
            report["summary"] = summarise_plan(plan)["counts"]
            report["source"] = "fixture" if self.simulate else "terraform plan"
            return report

        return self.call("tf_policy_check", {"directory": directory, "workspace": workspace}, body, **kw)

    # ------------------------------------------------------------------ helper
    def _load_plan(self, directory: str) -> dict[str, Any]:
        if self.simulate:
            assert self.settings is not None
            fixture = self.settings.root / "fixtures" / "terraform" / "plan.json"
            if fixture.is_file():
                with fixture.open("r", encoding="utf-8") as fh:
                    return json.load(fh)
            return simulation.TERRAFORM_PLAN
        workdir = self._resolve_dir(directory)
        plan_file = workdir / ".copilot.tfplan"
        planned = self._terraform(directory, ["plan", "-no-color", "-input=false", f"-out={plan_file.name}"], timeout=300)
        if planned["exit_code"] not in (0, 2):
            raise RuntimeError(f"terraform plan failed: {planned.get('stderr') or planned.get('stdout')}")
        shown = self._terraform(directory, ["show", "-json", plan_file.name], timeout=120)
        try:
            return json.loads(shown.get("stdout") or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"could not parse terraform show output: {exc}") from exc


def _count_tf_files(path: Path) -> int:
    return len(list(path.rglob("*.tf"))) if path.exists() else 0


def _static_lint(path: Path) -> list[dict[str, str]]:
    """Cheap checks that do not need providers: unpinned versions, missing tags."""
    issues: list[dict[str, str]] = []
    if not path.exists():
        return [{"severity": "error", "summary": f"directory {path} does not exist"}]
    for file in sorted(path.rglob("*.tf")):
        text = file.read_text(encoding="utf-8", errors="replace")
        rel = file.name
        if "required_version" not in text and file.name in {"versions.tf", "main.tf"}:
            issues.append({"severity": "warning", "summary": f"{rel}: no required_version constraint"})
        if 'source = "' in text and "?ref=" not in text and "git::" in text:
            issues.append({"severity": "warning", "summary": f"{rel}: git module source without a pinned ?ref="})
        if "0.0.0.0/0" in text:
            issues.append({"severity": "error", "summary": f"{rel}: literal 0.0.0.0/0 in configuration"})
    return issues
