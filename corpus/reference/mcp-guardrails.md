---
title: MCP Tooling Guardrails for Platform Agents
doc_type: reference
services: [platform]
owners: [platform-sre]
---

# MCP Tooling Guardrails for Platform Agents

## Why this exists

MCP gives an LLM a tool surface. On a platform team that surface includes kubectl, Terraform and CI/CD triggers. Without a policy engine between the model and the tool, a fluent hallucination becomes a cluster mutation.

## Non-negotiables

1. **Default deny.** Unknown tools are refused.
2. **Read-only by default.** Mutating tools require an explicit mode change, an approval token and a change/incident id in the reason.
3. **Dry-run first.** Mutations execute as dry-run unless the caller sets confirm and the mode allows it.
4. **Namespace / workspace / repo allowlists.** Production is not a parameter the model gets to pass.
5. **Apply is not a tool.** Terraform apply and destroy are owned by the pipeline.
6. **Everything is audited.** Every decision and every result lands in a hash-chained log.
7. **Secrets never leave.** Outputs are redacted before they return to the model or the operator.

## Mapping to this repository

| Control | Where it lives |
| --- | --- |
| Mode, allowlists, rate limits | `config/policy.yaml` |
| Enforcement | `copilot.guardrails.policy.PolicyEngine` |
| Redaction | `copilot.guardrails.redaction.Redactor` |
| Audit trail | `copilot.guardrails.audit.AuditLog` |
| Tool surface | `copilot.mcp_servers.*` |
