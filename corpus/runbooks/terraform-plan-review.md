---
title: Terraform Plan Review Checklist
doc_type: runbook
services: [terraform]
namespace: platform
severity: Sev-3
signatures: [tf plan, replace, destroy]
owners: [platform-infra]
---

# Terraform Plan Review Checklist

## When to use

Before any merge that changes infrastructure. The agent may summarise the plan and run the policy check; a human still owns the approve/block decision for high-risk changes.

## Review steps

1. Confirm formatting and validation are clean (`terraform fmt -check`, `terraform validate`).
2. Read the plan summary counts. Any `destroy` or `replace` on a stateful resource is a stop-the-line until justified.
3. Reject plans that:
   - open `0.0.0.0/0` on database or admin ports,
   - disable `deletion_protection` on RDS / similar,
   - widen IAM with `Action = "*"` or `Resource = "*"`,
   - replace an EKS cluster, RDS instance or stateful node group without a documented migration.
4. Production workspace changes require a CHG ticket and dual approval. Agents must not target `prod`.
5. Apply happens only in CI after the checks above pass. Local `terraform apply` against shared state is forbidden.

## Verification after apply

- Plan was empty on the subsequent CI run (no residual drift).
- Application synthetic probes still green.
- Cost anomaly alert has not fired for the new resources within 24 hours.
