---
title: INC-2041 Payments API OOM after cache expansion
doc_type: rca
services: [payments-api]
namespace: payments
severity: Sev-1
incident_id: INC-2041
date: 2024-11-18
---

# INC-2041 — Payments API OOM after cache expansion

## Summary

`payments-api` build `2024.11.3` began CrashLooping with `OOMKilled` within minutes of a staging deploy. Settlement success rate fell from 99.7% to 61% for 47 minutes. Recovery was a pipeline rollback to revision 41 (build `2024.11.2`).

## Impact

- Duration: 47 minutes (detect 2m, mitigate 11m, verify 34m).
- Settlement API availability: 61% during the window.
- Checkout conversion: −18% versus the same hour the previous week.
- No data loss. Approximately 12k settlements were retried successfully after recovery.

## Timeline

| Time (UTC) | Event |
| --- | --- |
| 02:31 | Deploy staging workflow completed for `payments-api:2024.11.3`. |
| 02:33 | First OOMKilled event on `payments-api-7d9f8c6b4-2xk9p`. |
| 02:35 | Alert `PaymentsSettlementsErrorBudgetBurn` fired. On-call acknowledged. |
| 02:38 | On-call confirmed OOM via `kubectl describe` and `--previous` logs. |
| 02:41 | Integration-tests workflow failed: settlements-e2e exceeded the test container memory limit. |
| 02:44 | Rollback workflow dispatched targeting revision 41. |
| 02:48 | Ready replicas restored. Error rate declining. |
| 03:22 | Declared mitigated. Settlements backlog drained. |

## Root cause

Build `2024.11.3` removed the soft bound on the in-process settlement cache and raised the warm-set from ~80k to 250k entries. The Deployment memory limit had been lowered from `1280Mi` to `768Mi` in the same release train (Terraform PR #884) under the assumption that the cache was still bounded. The process reached the cgroup limit during cache warm and was SIGKILL'd by the kernel. Kubernetes reported `OOMKilled` / exit 137 and restarted the container into CrashLoopBackOff.

## Contributing factors

- Limit reduction and cache expansion shipped in the same release train with no joint load test.
- The integration-tests job used a higher memory limit than production, so the failure was caught only after staging deploy, not in CI.
- No alert existed on `container_memory_working_set_bytes / limit` approaching 90%.

## Detection gaps

- First signal was the error-budget burn, not a memory saturation alert.
- `--previous` logs were nearly lost when a well-meaning restart was suggested in the incident channel; the runbook's "do not restart first" guidance prevented it.

## Action items

| Item | Owner role | Status |
| --- | --- | --- |
| Restore memory limit to 1280Mi via Terraform and pin cache soft budget | payments-platform | Done |
| Add CI job that runs settlements-e2e under the production memory limit | platform-release | Open |
| Alert on working-set > 90% of limit for 5m | observability | Open |
| Update payments-api OOM runbook with the 2024.11.3 signature | payments-platform | Done |
| Require coupled app+limit changes to share a load-test gate in the deploy workflow | platform-release | Open |
