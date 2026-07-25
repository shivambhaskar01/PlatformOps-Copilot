---
title: Node CPU Throttling
doc_type: runbook
services: [checkout-web]
namespace: checkout
severity: Sev-3
signatures: [throttling, CFS, latency]
owners: [platform-compute]
---

# Node CPU Throttling

## Symptoms

- Application p99 latency rises without a matching rise in request rate.
- `container_cpu_cfs_throttled_seconds_total` climbing for the workload.
- HPA does not scale: it sees low *usage* while the container is being throttled against its limit.

## Immediate checks

```bash
kubectl top pods -n checkout
kubectl describe pod <pod> -n checkout | grep -A8 Limits
# Confirm throttling via metrics:
# rate(container_cpu_cfs_throttled_seconds_total{namespace="checkout"}[5m])
```

## Mitigation

1. Raise the CPU **limit** (not the request) for the affected Deployment if the quota allows it. Requests control scheduling; limits control throttling.
2. If many pods on the same node are throttling, cordon the node and drain after confirming capacity elsewhere. Do not delete the node until the autoscaler has provisioned a replacement.
3. Long-term: right-size via the Vertical Pod Autoscaler recommendation and commit the new values through Terraform / Helm values. Ad-hoc `kubectl edit` is a bridge, not a fix.

## Verification

- Throttled seconds rate near zero for 30 minutes.
- p99 latency back within SLO.
- HPA reacts to real load again (replica count moves with request rate).
