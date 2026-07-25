---
title: Platform Change Management Standard
doc_type: reference
services: [platform]
owners: [platform-sre]
---

# Platform Change Management Standard

## Principles

1. Every production change has a CHG id. No exceptions for "tiny" changes.
2. Apply paths are pipelines. Engineers do not hold long-lived cloud credentials that can mutate production.
3. Agents may propose and dry-run. Agents may not apply.

## Risk tiers

| Tier | Examples | Approvals | Soak |
| --- | --- | --- | --- |
| Low | docs, alert thresholds, non-serving config | 1 peer | none |
| Medium | Deployment image bump, HPA change, non-stateful Terraform update | 1 peer + on-call ack | 30m staging |
| High | RDS, IAM, security groups, EKS, stateful replaces | 2 peers + manager | 24h staging |
| Critical | Break-glass production mutation | Incident commander | n/a |

## Forbidden without break-glass

- `terraform apply` against the production workspace from a laptop.
- Disabling `deletion_protection` on stateful stores.
- Opening `0.0.0.0/0` on administrative or database ports.
- Force-pushing to `main` or deleting release tags.
