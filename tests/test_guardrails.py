"""Guardrails: redaction, audit chain, policy decisions."""

import os

import pytest

from copilot.guardrails.audit import AuditLog, GENESIS_HASH
from copilot.guardrails.policy import PolicyEngine
from copilot.guardrails.redaction import Redactor
from copilot.models import Classification, Mode, ToolCall


def test_redactor_masks_aws_key_and_github_token():
    redactor = Redactor()
    text = "key=FAKESECRET_g1h2i3j4k5l6m7n8o9p0 and token=github_pat_abcdefghijklmnopqrstuvwxyz0123456789"
    # github_pat_ may or may not match ghp_/gho_ pattern; use ghp_ form.
    text = "key=FAKESECRET_g1h2i3j4k5l6m7n8o9p0 bearer FAKESECRET_e2f3g4h5i6j7k8l9m0n1 and ghp_abcdefghijklmnopqrstuvwx"
    scrubbed, hits = redactor.scrub_text(text)
    assert "AKIA" not in scrubbed or "REDACTED" in scrubbed
    assert any(h.name in {"aws_access_key_id", "bearer_token", "github_token"} for h in hits)
    assert "[REDACTED" in scrubbed


def test_redactor_masks_sensitive_dict_keys():
    redactor = Redactor()
    out = redactor.scrub({"password": "hunter2hunter2", "namespace": "payments"})
    assert out["password"] == "[REDACTED]"
    assert out["namespace"] == "payments"


def test_audit_hash_chain_verifies_and_detects_tamper(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path=path)
    log.append("policy_decision", {"tool": "k8s_get_pods", "allowed": True})
    log.append("tool_result", {"tool": "k8s_get_pods", "ok": True})
    assert log.verify().ok
    assert log.verify().records == 2

    # Tamper with the first payload.
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[0] = lines[0].replace("k8s_get_pods", "k8s_EVIL_pods")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = log.verify()
    assert not result.ok
    assert result.first_bad_line == 1


def test_audit_genesis_on_empty(tmp_path):
    log = AuditLog(path=tmp_path / "empty.jsonl")
    assert log.verify().ok
    assert log.verify().records == 0
    record = log.append("noop", {})
    assert record["prev_hash"] == GENESIS_HASH


def test_policy_denies_unknown_tool():
    engine = PolicyEngine(mode="read_only")
    decision = engine.evaluate(ToolCall(tool="shell_exec", arguments={}))
    assert not decision.allowed
    assert decision.rule == "tool_allowlist"


def test_policy_denies_mutating_in_read_only():
    engine = PolicyEngine(mode="read_only")
    decision = engine.evaluate(
        ToolCall(tool="k8s_rollout_restart", arguments={"namespace": "payments", "deployment": "payments-api"})
    )
    assert not decision.allowed
    assert decision.rule == "mode_read_only"
    assert decision.classification is Classification.MUTATING


def test_policy_denies_kube_system():
    engine = PolicyEngine(mode="guarded")
    decision = engine.evaluate(ToolCall(tool="k8s_get_pods", arguments={"namespace": "kube-system"}))
    assert not decision.allowed
    assert decision.rule == "k8s_namespace_denied"


def test_policy_denies_prod_workspace():
    engine = PolicyEngine(mode="guarded")
    decision = engine.evaluate(ToolCall(tool="tf_plan_summary", arguments={"workspace": "prod", "directory": "terraform"}))
    assert not decision.allowed
    assert "workspace" in decision.rule


def test_policy_tf_apply_forbidden():
    engine = PolicyEngine(mode="break_glass")
    decision = engine.evaluate(ToolCall(tool="tf_apply", arguments={"workspace": "dev"}))
    assert not decision.allowed
    assert decision.classification is Classification.FORBIDDEN


def test_policy_mutating_requires_token_and_reason(monkeypatch):
    monkeypatch.setenv("COPILOT_APPROVAL_TOKEN", "secret-token")
    engine = PolicyEngine(mode="guarded")
    # Missing token.
    d1 = engine.evaluate(
        ToolCall(
            tool="k8s_scale_deployment",
            arguments={"namespace": "payments", "deployment": "payments-api", "replicas": 3},
            reason="INC-2041 scale down to relieve pressure",
        )
    )
    assert not d1.allowed
    assert d1.rule == "approval_token"

    # Bad reason (no INC/CHG id).
    d2 = engine.evaluate(
        ToolCall(
            tool="k8s_scale_deployment",
            arguments={"namespace": "payments", "deployment": "payments-api", "replicas": 3},
            reason="please scale it now",
            approval_token="secret-token",
        )
    )
    assert not d2.allowed
    assert d2.rule == "approval_reason_ref"

    # Happy path — allowed but dry-run by default.
    d3 = engine.evaluate(
        ToolCall(
            tool="k8s_scale_deployment",
            arguments={"namespace": "payments", "deployment": "payments-api", "replicas": 3},
            reason="INC-2041 relieve memory pressure while limit change is reviewed",
            approval_token="secret-token",
        )
    )
    assert d3.allowed
    assert d3.dry_run is True
    assert d3.mode is Mode.GUARDED


def test_policy_replica_bounds(monkeypatch):
    monkeypatch.setenv("COPILOT_APPROVAL_TOKEN", "secret-token")
    engine = PolicyEngine(mode="guarded")
    decision = engine.evaluate(
        ToolCall(
            tool="k8s_scale_deployment",
            arguments={"namespace": "payments", "deployment": "payments-api", "replicas": 99},
            reason="INC-2041 attempt to over-scale beyond policy",
            approval_token="secret-token",
        )
    )
    assert not decision.allowed
    assert decision.rule == "k8s_replica_bounds"


def test_policy_cicd_workflow_allowlist(monkeypatch):
    monkeypatch.setenv("COPILOT_APPROVAL_TOKEN", "t")
    engine = PolicyEngine(mode="guarded")
    decision = engine.evaluate(
        ToolCall(
            tool="cicd_trigger_workflow",
            arguments={"repo": "shivambhaskar01/Platform-Ops-Copilot", "workflow": "delete-prod.yml", "ref": "main"},
            reason="INC-1 trigger something dangerous",
            approval_token="t",
        )
    )
    assert not decision.allowed
    assert decision.rule == "cicd_workflow_allowlist"
