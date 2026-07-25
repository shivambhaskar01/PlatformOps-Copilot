---
title: Payments API CrashLoop / OOMKilled
doc_type: runbook
services: [payments-api]
namespace: payments
severity: Sev-1
signatures: [OOMKilled, CrashLoopBackOff, exit 137]
owners: [payments-platform]
---

# Payments API CrashLoop / OOMKilled

## Symptoms

- `payments-api` pods flip between `Running` and `CrashLoopBackOff`.
- `kubectl describe pod` shows `Last State: Terminated` with `Reason: OOMKilled` and `Exit Code: 137`.
- Checkout and settlement error rates climb; upstream callers see `503` and elevated p99 latency.
- Deployment conditions: `Available=False`, often progressing to `ProgressDeadlineExceeded`.

## Immediate checks

1. Confirm the blast radius.

```bash
kubectl get deploy payments-api -n payments
kubectl get pods -n payments -l app=payments-api -o wide
kubectl get events -n payments --field-selector type=Warning --sort-by=.lastTimestamp
```

2. Confirm the termination reason is OOM, not a bad image or a config error.

```bash
kubectl describe pod <pod> -n payments | grep -A6 "Last State"
kubectl logs <pod> -n payments --previous --tail=200
```

3. Check current memory against the limit. If `WorkingSet` is within ~5% of the limit and the last state is OOMKilled, this is the runbook.

```bash
kubectl top pods -n payments -l app=payments-api
kubectl get deploy payments-api -n payments -o jsonpath="{.spec.template.spec.containers[0].resources}"
```

4. Identify the last healthy revision before the current image.

```bash
kubectl rollout history deployment/payments-api -n payments
```

## Mitigation

Prefer rollback over a live limit bump. A limit bump without understanding the regression hides the defect and risks node pressure.

1. If a previous revision was healthy and the current revision never became ready, roll back via the pipeline (not by hand-editing the cluster):

```bash
# Prefer: trigger the rollback.yml workflow with service=payments-api and the previous revision.
# Manual last resort (requires change record):
kubectl rollout undo deployment/payments-api -n payments --to-revision=<previous>
```

2. If rollback is blocked and traffic must be restored immediately, temporarily raise the memory limit to the value documented under **Known good limits**, then open a change to make it permanent in Terraform. Do not leave an ad-hoc `kubectl edit` as the source of truth.

3. Do **not** restart the deployment as a first action: a restart destroys the `--previous` logs that contain the smoking gun and will simply recreate OOMKilled pods.

4. Scale down only as a pressure-relief measure if nodes are themselves under memory pressure. Scaling up while OOMKilled is active makes the outage worse.

## Known good limits

| Build | Memory request | Memory limit | Notes |
| --- | --- | --- | --- |
| ≤ 2024.11.2 | 512Mi | 1280Mi | Settlement cache bounded |
| 2024.11.3 | 512Mi | 768Mi | Regression: unbounded cache warm; do not keep |

## Verification

- Ready replicas equal desired replicas for at least 10 minutes.
- No new OOMKilled events in the namespace.
- Settlement p99 < 400ms and error rate < 0.5%.
- `--previous` logs of a recovered pod no longer end in an OOM kill.

## Escalation

- Page payments-platform if rollback does not restore readiness within 10 minutes.
- Engage capacity-planning if node WorkingSet climbs after a limit increase.
- File an RCA within 48 hours; link the failing build and the Terraform PR that introduced the lower limit.
