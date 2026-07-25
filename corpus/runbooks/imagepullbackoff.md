---
title: ImagePullBackOff
doc_type: runbook
services: []
namespace: platform
severity: Sev-2
signatures: [ImagePullBackOff, ErrImagePull]
owners: [platform-release]
---

# ImagePullBackOff

## Symptoms

- New pods stuck in `ImagePullBackOff` or `ErrImagePull`.
- `kubectl describe pod` Events show `Failed to pull image` with either `manifest unknown`, `unauthorized`, or a TLS / network error.

## Immediate checks

```bash
kubectl describe pod <pod> -n <ns> | grep -A20 Events
kubectl get deploy <name> -n <ns> -o jsonpath="{.spec.template.spec.containers[*].image}"
```

Decide which failure mode you have:

| Message fragment | Cause | Action |
| --- | --- | --- |
| `manifest unknown` | tag does not exist or was garbage-collected | pin to a digest that still exists; re-run the build |
| `unauthorized` / `denied` | imagePullSecret missing, expired, or wrong registry | refresh the pull secret; confirm ServiceAccount mounts it |
| `x509` / `timeout` | registry network path | check egress / registry endpoint; not an app problem |

## Mitigation

1. Never "fix" a bad tag by pointing production at `latest`. Pin a known-good digest from the previous successful deploy.
2. If the pull secret rotated, update it via the sealed-secret / external-secrets pipeline; do not paste credentials into the cluster.
3. Trigger the deploy workflow for the previous green artifact once the pull path is restored.

## Verification

- Pods reach `Running` / `Ready`.
- ReplicaSets no longer show `ImagePullBackOff` in `kubectl get rs`.
- No new `Failed` events for the image in 15 minutes.
