"""MCP server construction and tool registration."""

import pytest

from copilot.mcp_servers import knowledge, kubernetes_server, terraform_server, cicd_server


@pytest.fixture(autouse=True)
def _force_hashing(monkeypatch, settings):
    # Ensure server build does not try to download models.
    monkeypatch.setenv("COPILOT_OFFLINE", "1")
    monkeypatch.setenv("COPILOT_SIMULATE", "1")


def _tool_names(server) -> set[str]:
    # FastMCP keeps tools in _tool_manager._tools across versions.
    manager = getattr(server, "_tool_manager", None) or getattr(server, "._tool_manager", None)
    if manager is None:
        # Fall back to list_tools coroutine if present — call the private map.
        tools = getattr(server, "tools", None)
        if isinstance(tools, dict):
            return set(tools)
        pytest.skip("cannot introspect FastMCP tools on this mcp version")
    tools = getattr(manager, "_tools", {})
    return set(tools)


def test_knowledge_server_registers_expected_tools(settings):
    server = knowledge.build()
    names = _tool_names(server)
    assert {"kb_search", "kb_answer", "kb_list_runbooks", "triage_incident"} <= names


def test_kubernetes_server_registers_expected_tools(settings):
    server = kubernetes_server.build()
    names = _tool_names(server)
    assert "k8s_deployment_health" in names
    assert "k8s_rollout_restart" in names
    assert "k8s_scale_deployment" in names


def test_terraform_server_has_no_apply_tool(settings):
    server = terraform_server.build()
    names = _tool_names(server)
    assert "tf_policy_check" in names
    assert "tf_apply" not in names
    assert "tf_destroy" not in names


def test_cicd_server_registers_trigger_and_rollback(settings):
    server = cicd_server.build()
    names = _tool_names(server)
    assert {"cicd_list_workflows", "cicd_run_status", "cicd_trigger_workflow", "cicd_rollback_release"} <= names
