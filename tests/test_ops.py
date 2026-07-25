"""Ops adapters and Terraform policy evaluation."""

import os

from copilot.guardrails.policy import PolicyEngine
from copilot.ops.cicd import CicdOps
from copilot.ops.kubernetes import KubernetesOps
from copilot.ops.terraform import TerraformOps, evaluate_plan, summarise_plan
from copilot.ops import simulation


def test_summarise_and_evaluate_fixture_plan():
    plan = simulation.TERRAFORM_PLAN
    summary = summarise_plan(plan)
    assert summary["counts"]["replace"] >= 1
    assert summary["counts"]["create"] >= 1

    report = evaluate_plan(plan)
    assert report["verdict"] == "block"
    rules = {f["rule"] for f in report["findings"]}
    assert "world_open_ingress" in rules
    assert "deletion_protection_removed" in rules
    assert "irreversible_change" in rules


def test_k8s_deployment_health_simulated(settings):
    ops = KubernetesOps(settings=settings, policy=PolicyEngine(mode="read_only"), session_id="test")
    result = ops.deployment_health(namespace="payments", deployment="payments-api")
    assert result.ok
    assert result.simulated
    assert result.output["healthy"] is False
    assert result.output["oomkilled_pods"]
    assert result.output["previous_healthy_revision"] == 41


def test_k8s_denies_kube_system(settings):
    ops = KubernetesOps(settings=settings, policy=PolicyEngine(mode="read_only"), session_id="test")
    result = ops.get_pods(namespace="kube-system")
    assert not result.ok
    assert result.decision is not None
    assert result.decision.rule == "k8s_namespace_denied"


def test_k8s_mutating_dry_run_when_approved(settings, monkeypatch):
    monkeypatch.setenv("COPILOT_APPROVAL_TOKEN", "approve-me")
    ops = KubernetesOps(settings=settings, policy=PolicyEngine(mode="guarded"), session_id="test")
    result = ops.rollout_restart(
        namespace="payments",
        deployment="payments-api",
        reason="INC-2041 restart after evidence collected",
        approval_token="approve-me",
    )
    assert result.ok
    assert result.decision.dry_run is True
    assert result.output["executed"] is False


def test_terraform_policy_check_blocks(settings):
    ops = TerraformOps(settings=settings, policy=PolicyEngine(mode="read_only"), session_id="test")
    result = ops.policy_check(directory="terraform", workspace="dev")
    assert result.ok
    assert result.output["verdict"] == "block"
    assert result.output["finding_count"] >= 2


def test_terraform_rejects_prod_workspace(settings):
    ops = TerraformOps(settings=settings, policy=PolicyEngine(mode="guarded"), session_id="test")
    result = ops.plan_summary(directory="terraform", workspace="prod")
    assert not result.ok


def test_cicd_lists_workflows_simulated(settings):
    ops = CicdOps(settings=settings, policy=PolicyEngine(mode="read_only"), session_id="test")
    result = ops.list_workflows(repo="shivambhaskar01/Platform-Ops-Copilot")
    assert result.ok
    assert result.simulated
    assert any(w["path"].endswith("rollback.yml") for w in result.output["workflows"])


def test_cicd_trigger_dry_run(settings, monkeypatch):
    monkeypatch.setenv("COPILOT_APPROVAL_TOKEN", "approve-me")
    ops = CicdOps(settings=settings, policy=PolicyEngine(mode="guarded"), session_id="test")
    result = ops.trigger_workflow(
        workflow="rollback.yml",
        repo="shivambhaskar01/Platform-Ops-Copilot",
        reason="INC-2041 roll back payments-api to revision 41",
        approval_token="approve-me",
    )
    assert result.ok
    assert result.output["dispatched"] is False
    assert result.output["dry_run"] is True
