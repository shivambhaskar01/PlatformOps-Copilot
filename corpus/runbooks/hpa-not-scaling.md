---
title: HPA Not Scaling
doc_type: runbook
services: [checkout-web]
namespace: checkout
severity: Sev-3
signatures: [HPA, FailedGetResourceMetric, autoscaling]
owners: [platform-compute]
---

# HPA Not Scaling

## Symptoms

- HorizontalPodAutoscaler stuck at `minReplicas` under load, or stuck at `maxReplicas` with unused capacity.
- Condition `FailedGetResourceMetric` or `FailedGetExternalMetric` on the HPA.

## Immediate checks

```bash
kubectl describe hpa -n checkout
kubectl get --raw /apis/metrics.k8s.io/v1beta1/namespaces/checkout/pods | head
kubectl top pods -n checkout
```

## Mitigation

1. If metrics-server is down: restore it first. No amount of HPA tuning helps without metrics.
2. If the metric is present but the target is wrong (e.g. CPU target 80% while pods are throttled by a low limit): fix the resource limit / request, then revisit the target.
3. External metrics (queue depth, RPS): confirm the adapter and the metric name; a renamed Prometheus metric silently disables scaling.

## Verification

- `kubectl describe hpa` shows a current metric value, not `<unknown>`.
- Replica count moves when synthetic load is applied and returns when load is removed.
