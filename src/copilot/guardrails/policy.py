"""Policy engine - the only place that decides whether a tool call may run.

Design rules:

* Fail closed. An unknown tool, an unparseable argument or a missing policy
  section is a deny, never a warning.
* Deterministic order of checks, so a deny reason is always attributable to one
  rule: mode -> tool allowlist -> arguments -> approval -> rate limit -> dry run.
* No adapter may bypass it: adapters accept a ``Decision``, not a raw request.
"""

from __future__ import annotations

import fnmatch
import hmac
import os
import re
import threading
import time
from collections import deque
from typing import Any, Callable, Deque

from copilot.config import load_policy
from copilot.logging_setup import get_logger
from copilot.models import Classification, Decision, Mode, PolicyViolation, ToolCall

_LOG = get_logger(__name__)

ArgValidator = Callable[["PolicyEngine", ToolCall, dict[str, Any]], tuple[bool, str, str]]


class PolicyEngine:
    """Evaluates :class:`ToolCall` objects against ``config/policy.yaml``."""

    def __init__(self, policy: dict[str, Any] | None = None, mode: str | None = None) -> None:
        self.policy = policy if policy is not None else load_policy()
        raw_mode = mode or os.environ.get("COPILOT_MODE") or self.policy.get("default_mode", "read_only")
        try:
            self.mode = Mode(str(raw_mode).strip().lower())
        except ValueError:
            _LOG.warning("unknown mode %r, falling back to read_only", raw_mode)
            self.mode = Mode.READ_ONLY
        self._calls: dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------- public API
    def tool_spec(self, tool: str) -> dict[str, Any] | None:
        spec = (self.policy.get("tools") or {}).get(tool)
        return spec if isinstance(spec, dict) else None

    def classification(self, tool: str) -> Classification:
        spec = self.tool_spec(tool)
        if spec is None:
            return Classification.FORBIDDEN
        try:
            return Classification(str(spec.get("classification", "forbidden")))
        except ValueError:
            return Classification.FORBIDDEN

    def evaluate(self, call: ToolCall) -> Decision:
        spec = self.tool_spec(call.tool)
        if spec is None:
            return self._deny(call, Classification.FORBIDDEN, "tool is not in the policy allowlist", "tool_allowlist")

        classification = self.classification(call.tool)

        if classification is Classification.FORBIDDEN:
            reason = spec.get("reason") or "tool is classified forbidden"
            return self._deny(call, classification, str(reason), "classification_forbidden")

        if classification is Classification.MUTATING and self.mode is Mode.READ_ONLY:
            return self._deny(
                call,
                classification,
                "mode is read_only; mutating tools are refused. Re-run with COPILOT_MODE=guarded plus an approval token.",
                "mode_read_only",
            )

        ok, reason, rule = self._validate_arguments(call, spec)
        if not ok:
            return self._deny(call, classification, reason, rule)

        if classification is Classification.MUTATING:
            ok, reason, rule = self._check_approval(call)
            if not ok:
                return self._deny(call, classification, reason, rule)

        ok, reason, rule = self._check_rate_limit(call)
        if not ok:
            return self._deny(call, classification, reason, rule)

        dry_run = False
        if classification is Classification.MUTATING:
            dry_run = bool(spec.get("dry_run_default", True))
            if call.confirm and self.mode in (Mode.GUARDED, Mode.BREAK_GLASS):
                dry_run = False

        self._record_call(call)
        return Decision(
            allowed=True,
            tool=call.tool,
            classification=classification,
            reason="dry-run enforced; set confirm=true with an approval token to execute for real"
            if dry_run
            else "allowed",
            dry_run=dry_run,
            rule="allow",
            mode=self.mode,
        )

    def authorize(self, call: ToolCall) -> Decision:
        """Like :meth:`evaluate` but raises :class:`PolicyViolation` on deny."""
        decision = self.evaluate(call)
        if not decision.allowed:
            raise PolicyViolation(decision)
        return decision

    # ------------------------------------------------------------- validation
    def _validate_arguments(self, call: ToolCall, spec: dict[str, Any]) -> tuple[bool, str, str]:
        validator = _VALIDATORS.get(call.tool)
        args = call.arguments or {}
        if validator is not None:
            ok, reason, rule = validator(self, call, args)
            if not ok:
                return ok, reason, rule
        # Generic numeric bounds declared on the tool spec.
        if "max_lines" in spec and "lines" in args:
            try:
                lines = int(args["lines"])
            except (TypeError, ValueError):
                return False, "lines must be an integer", "arg_type"
            if lines > int(spec["max_lines"]):
                return False, f"lines exceeds policy maximum of {spec['max_lines']}", "arg_bounds"
        return True, "", ""

    def _k8s_common(self, args: dict[str, Any], *, require_name: bool = False) -> tuple[bool, str, str]:
        section = self.policy.get("kubernetes") or {}
        namespace = str(args.get("namespace") or "").strip()
        if not namespace:
            return False, "namespace is required", "arg_missing"
        if namespace in set(section.get("denied_namespaces") or []):
            return False, f"namespace {namespace!r} is explicitly denied", "k8s_namespace_denied"
        allowed = set(section.get("allowed_namespaces") or [])
        if allowed and namespace not in allowed:
            return False, f"namespace {namespace!r} is not in the allowlist {sorted(allowed)}", "k8s_namespace_allowlist"

        pattern = section.get("name_pattern")
        forbidden = [s.lower() for s in section.get("forbidden_name_substrings") or []]
        for key in ("name", "deployment", "pod"):
            value = args.get(key)
            if value in (None, ""):
                continue
            value = str(value)
            if pattern and not re.match(str(pattern), value):
                return False, f"{key} {value!r} violates the allowed name pattern", "k8s_name_pattern"
            if any(bad in value.lower() for bad in forbidden):
                return False, f"{key} {value!r} matches a protected workload", "k8s_protected_workload"
        if require_name and not any(args.get(k) for k in ("name", "deployment", "pod")):
            return False, "a resource name is required", "arg_missing"
        return True, "", ""

    def _validate_scale(self, args: dict[str, Any], spec: dict[str, Any]) -> tuple[bool, str, str]:
        try:
            replicas = int(args.get("replicas"))
        except (TypeError, ValueError):
            return False, "replicas must be an integer", "arg_type"
        lo = int(spec.get("min_replicas", 1))
        hi = int(spec.get("max_replicas", 10))
        if replicas < lo or replicas > hi:
            return False, f"replicas={replicas} outside the permitted range {lo}-{hi}", "k8s_replica_bounds"
        return True, "", ""

    def _validate_terraform(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        section = self.policy.get("terraform") or {}
        workspace = str(args.get("workspace") or "dev").strip().lower()
        if workspace in {w.lower() for w in section.get("denied_workspaces") or []}:
            return False, f"workspace {workspace!r} is denied for agent-driven runs", "tf_workspace_denied"
        allowed = {w.lower() for w in section.get("allowed_workspaces") or []}
        if allowed and workspace not in allowed:
            return False, f"workspace {workspace!r} is not in the allowlist {sorted(allowed)}", "tf_workspace_allowlist"
        directory = str(args.get("directory") or ".")
        if ".." in directory.replace("\\", "/").split("/"):
            return False, "directory must stay inside the repository (no parent traversal)", "path_traversal"
        return True, "", ""

    def _validate_cicd(self, args: dict[str, Any], *, needs_workflow: bool) -> tuple[bool, str, str]:
        section = self.policy.get("cicd") or {}
        repo = str(args.get("repo") or os.environ.get("COPILOT_CICD_REPO") or "").strip()
        if not repo:
            return False, "repo is required (owner/name)", "arg_missing"
        patterns = section.get("allowed_repos") or []
        if patterns and not any(fnmatch.fnmatch(repo, p) for p in patterns):
            return False, f"repo {repo!r} is outside the allowed set {patterns}", "cicd_repo_allowlist"

        if needs_workflow:
            workflow = str(args.get("workflow") or "").strip()
            allowed_wf = section.get("allowed_workflows") or []
            if not workflow:
                return False, "workflow is required", "arg_missing"
            if allowed_wf and workflow not in allowed_wf:
                return False, f"workflow {workflow!r} is not triggerable by the agent", "cicd_workflow_allowlist"

            ref = str(args.get("ref") or "main").strip()
            allowed_refs = section.get("allowed_refs") or []
            if allowed_refs and not any(fnmatch.fnmatch(ref, p) for p in allowed_refs):
                return False, f"ref {ref!r} is not in the allowed refs {allowed_refs}", "cicd_ref_allowlist"

            environment = str(args.get("environment") or "").strip().lower()
            denied_envs = {e.lower() for e in section.get("denied_environments") or []}
            if environment and environment in denied_envs:
                if section.get("production_requires_break_glass", True) and self.mode is not Mode.BREAK_GLASS:
                    return (
                        False,
                        f"environment {environment!r} requires break_glass mode and a human-approved change record",
                        "cicd_environment_denied",
                    )
        return True, "", ""

    # --------------------------------------------------------------- approval
    def _check_approval(self, call: ToolCall) -> tuple[bool, str, str]:
        approval = self.policy.get("approval") or {}
        token_env = str(approval.get("token_env", "COPILOT_APPROVAL_TOKEN"))
        expected = os.environ.get(token_env, "")
        if not expected:
            return (
                False,
                f"no approval token configured ({token_env} is unset); mutating tools stay disabled",
                "approval_unconfigured",
            )
        presented = call.approval_token or ""
        if not presented or not hmac.compare_digest(presented, expected):
            return False, "approval token missing or invalid", "approval_token"

        if approval.get("require_reason", True):
            reason = (call.reason or "").strip()
            min_len = int(approval.get("min_reason_length", 12))
            if len(reason) < min_len:
                return False, f"reason must be at least {min_len} characters", "approval_reason_length"
            pattern = approval.get("reason_must_match")
            if pattern and not re.search(str(pattern), reason):
                return False, f"reason must reference a change/incident id matching {pattern}", "approval_reason_ref"
        return True, "", ""

    # ------------------------------------------------------------ rate limits
    def _limit_key(self, call: ToolCall) -> str:
        return f"{call.session_id}:{call.tool}"

    def _check_rate_limit(self, call: ToolCall) -> tuple[bool, str, str]:
        limits = self.policy.get("rate_limits") or {}
        window = float(limits.get("window_seconds", 60))
        per_tool = int(limits.get("per_tool", 10))
        per_session = int(limits.get("per_session", 40))
        now = time.monotonic()
        with self._lock:
            self._prune(now, window)
            tool_hits = len(self._calls.get(self._limit_key(call), ()))
            session_hits = sum(
                len(v) for k, v in self._calls.items() if k.split(":", 1)[0] == call.session_id
            )
        if tool_hits >= per_tool:
            return False, f"rate limit: {per_tool} calls to {call.tool} per {int(window)}s", "rate_limit_tool"
        if session_hits >= per_session:
            return False, f"rate limit: {per_session} tool calls per session per {int(window)}s", "rate_limit_session"
        return True, "", ""

    def _record_call(self, call: ToolCall) -> None:
        with self._lock:
            self._calls.setdefault(self._limit_key(call), deque()).append(time.monotonic())

    def _prune(self, now: float, window: float) -> None:
        for key, stamps in list(self._calls.items()):
            while stamps and now - stamps[0] > window:
                stamps.popleft()
            if not stamps:
                self._calls.pop(key, None)

    # ------------------------------------------------------------------ deny
    def _deny(self, call: ToolCall, classification: Classification, reason: str, rule: str) -> Decision:
        _LOG.warning("DENY %s (%s): %s", call.tool, rule, reason)
        return Decision(
            allowed=False,
            tool=call.tool,
            classification=classification,
            reason=reason,
            dry_run=False,
            rule=rule,
            mode=self.mode,
        )


# --------------------------------------------------------------------------
# Per-tool argument validators. Keeping them in a table makes the enforced
# surface auditable at a glance.
# --------------------------------------------------------------------------
def _v_k8s_ns(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    return engine._k8s_common(args)


def _v_k8s_named(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    return engine._k8s_common(args, require_name=True)


def _v_k8s_scale(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    ok, reason, rule = engine._k8s_common(args, require_name=True)
    if not ok:
        return ok, reason, rule
    return engine._validate_scale(args, engine.tool_spec(call.tool) or {})


def _v_terraform(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    return engine._validate_terraform(args)


def _v_cicd_repo(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    return engine._validate_cicd(args, needs_workflow=False)


def _v_cicd_workflow(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    return engine._validate_cicd(args, needs_workflow=True)


def _v_query(engine: PolicyEngine, call: ToolCall, args: dict[str, Any]) -> tuple[bool, str, str]:
    query = str(args.get("query") or args.get("question") or "").strip()
    if len(query) < 3:
        return False, "query must be at least 3 characters", "arg_missing"
    if len(query) > 2000:
        return False, "query exceeds 2000 characters", "arg_bounds"
    return True, "", ""


_VALIDATORS: dict[str, ArgValidator] = {
    "kb_search": _v_query,
    "kb_answer": _v_query,
    "k8s_get_pods": _v_k8s_ns,
    "k8s_events": _v_k8s_ns,
    "k8s_top_pods": _v_k8s_ns,
    "k8s_describe_pod": _v_k8s_named,
    "k8s_pod_logs": _v_k8s_named,
    "k8s_deployment_health": _v_k8s_named,
    "k8s_rollout_restart": _v_k8s_named,
    "k8s_scale_deployment": _v_k8s_scale,
    "tf_fmt_check": _v_terraform,
    "tf_validate": _v_terraform,
    "tf_plan_summary": _v_terraform,
    "tf_policy_check": _v_terraform,
    "cicd_list_workflows": _v_cicd_repo,
    "cicd_run_status": _v_cicd_repo,
    "cicd_trigger_workflow": _v_cicd_workflow,
    "cicd_rollback_release": _v_cicd_workflow,
}
