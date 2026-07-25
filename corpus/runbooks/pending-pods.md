---
title: Pending Pods / FailedScheduling
doc_type: runbook
services: []
namespace: platform
severity: Sev-2
signatures: [Pending, FailedScheduling]
owners: [platform-compute]
---

# Pending Pods / FailedScheduling

## Symptoms

- Pods remain `Pending`. Events show `FailedScheduling` with a reason such as `Insufficient cpu`, `Insufficient memory`, `node(s) had untolerated taint`, or `didn't match Pod's node affinity`.

## Immediate checks

```bash
kubectl describe pod <pod> -n <ns> | grep -A20 Events
kubectl get nodes -o custom-columns=NAME:.metadata.name,CPU:.status.allocatable.cpu,MEM:.status.allocatable.memory,TAINTS:.spec.taints
kubectl get pdb -A
```

## Mitigation

1. Resource pressure: raise the node group desired size via the autoscaler / Terraform, not by deleting pods.
2. Taints / affinity: either tolerate the taint deliberately or remove the affinity that pins the pod to an empty pool.
3. PDB blocking a drain: temporarily raise `maxUnavailable` only with a change record; restore it after the rollout.

## Verification

- Pending pods schedule and become Ready.
- Cluster autoscaler logs show a successful scale-up (if that was the path).
- No node left cordoned unintentionally.
