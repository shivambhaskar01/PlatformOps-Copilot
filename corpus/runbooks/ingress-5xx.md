---
title: Ingress 5xx Spike
doc_type: runbook
services: [ingress-nginx, checkout-web]
namespace: platform
severity: Sev-2
signatures: [5xx, 502, 503, 504]
owners: [platform-networking]
---

# Ingress 5xx Spike

## Symptoms

- Error-budget burn on the public ingress SLO.
- `nginx_ingress_controller_requests{status=~"5.."}` elevated.
- Downstream services may still look healthy; the failure is often between the controller and the upstream.

## Immediate checks

1. Confirm which status codes dominate and which upstream Service they target.

```bash
kubectl -n platform logs deploy/ingress-nginx-controller --tail=200 | grep -E " [45][0-9]{2} "
kubectl -n platform get ingress -A
```

2. Check upstream readiness. A `502` with healthy-looking pods usually means the Service selector drifted or the readiness probe is lying.

```bash
kubectl get endpoints -A | grep -v "<none>"
kubectl describe svc <upstream> -n <ns>
```

3. Distinguish timeout (`504`) from upstream refusal (`502`) from upstream overload (`503`).

## Mitigation

1. For `502` caused by empty Endpoints: restore the selector or fix the readiness probe; do not restart the ingress controller.
2. For `504`: raise the upstream timeout only after confirming the backend is slow, not dead. Document the new value in the ingress annotation and in Terraform.
3. For `503` from an overloaded upstream: follow that service's own runbook (scale, shed load, or roll back). The ingress is the messenger.
4. If a recent ingress-nginx chart upgrade correlates, roll the chart back via Argo CD; do not `helm rollback` out of band.

## Verification

- 5xx rate returns under the SLO burn threshold for 15 continuous minutes.
- Synthetic probe against the affected host returns 200.
- No new `Upstream timed out` or `connect() failed` lines in the controller log.
