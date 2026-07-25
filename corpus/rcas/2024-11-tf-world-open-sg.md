---
title: INC-2015 Terraform apply opened RDS to the world
doc_type: rca
services: [terraform, payments-db]
namespace: platform
severity: Sev-1
incident_id: INC-2015
date: 2024-11-02
---

# INC-2015 — Terraform apply opened RDS to the world

## Summary

A Terraform change intended to allow a new analytics subnet into the payments-db security group used `0.0.0.0/0` as a placeholder that was never replaced. The apply landed in staging. Detection was a config-policy alert; the rule was reverted in 9 minutes. No evidence of exploitation.

## Impact

- Staging RDS port 5432 reachable from the internet for 9 minutes.
- Production not affected (separate state, separate apply).
- Mandatory credential rotation for staging DB users.

## Root cause

No policy gate on `aws_security_group_rule` CIDR blocks before apply. Code review did not catch the placeholder.

## Action items

| Item | Owner role | Status |
| --- | --- | --- |
| Policy-as-code: deny 0.0.0.0/0 on ports 22, 5432, 3306, 27017, 6379 | platform-infra | Done |
| Agent/CI plan check fails closed on world-open ingress | platform-infra | Done |
| Staging DB credentials rotated; audit log reviewed | platform-security | Done |
| Production applies require dual approval regardless of plan size | platform-infra | Done |
