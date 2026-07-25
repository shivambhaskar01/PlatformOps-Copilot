---
title: PVC Pending / Volume Attach Failure
doc_type: runbook
services: []
namespace: platform
severity: Sev-2
signatures: [PVC Pending, FailedAttachVolume, FailedMount]
owners: [platform-storage]
---

# PVC Pending / Volume Attach Failure

## Symptoms

- Pods Pending with `FailedAttachVolume` or `FailedMount`.
- PersistentVolumeClaim stuck in `Pending`.

## Immediate checks

```bash
kubectl get pvc -A | grep -v Bound
kubectl describe pvc <pvc> -n <ns>
kubectl get storageclass
```

## Mitigation

1. `Pending` PVC with no matching StorageClass: fix the `storageClassName`; do not create a PV by hand in shared clusters.
2. Attach failure after a node death: wait for the CSI driver to detach, or explicitly detach via the cloud console if the driver is wedged. Force-deleting the pod before detach completes usually makes it worse.
3. Zone mismatch (volume in AZ-a, pod scheduled in AZ-b): constrain the workload with zone topology or use a regional disk class.

## Verification

- PVC is `Bound`.
- Pod reaches `Running` and the mount is present inside the container.
