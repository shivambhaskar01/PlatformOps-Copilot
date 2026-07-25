---
title: INC-1877 Ingress 502 after Service selector drift
doc_type: rca
services: [ingress-nginx, checkout-web]
namespace: platform
severity: Sev-2
incident_id: INC-1877
date: 2024-09-03
---

# INC-1877 — Ingress 502 after Service selector drift

## Summary

A label rename on `checkout-web` pods was merged without updating the Service selector. Endpoints went empty, the ingress returned `502`, and checkout was unavailable for 22 minutes.

## Impact

- Duration: 22 minutes.
- Checkout HTTP availability: 0% for the window.
- No payments impact (payments front door is a separate ingress).

## Timeline

| Time (UTC) | Event |
| --- | --- |
| 14:02 | Helm chart merged renaming pod label `app.kubernetes.io/name`. |
| 14:05 | Argo CD synced. New pods Ready; Service selector still pointed at the old label. |
| 14:06 | Endpoints object empty. Ingress 502 rate = 100%. |
| 14:08 | Alert fired. On-call confirmed empty Endpoints. |
| 14:18 | Selector patched via hotfix Helm values. Endpoints repopulated. |
| 14:28 | Declared mitigated. |

## Root cause

The Service selector was not updated in the same change as the pod labels. Kubernetes will happily keep a Service that selects nothing; the ingress then has nowhere to send traffic and returns 502.

## Contributing factors

- No CI check asserting that every Service selector matches at least one Pod label set in the same chart.
- Synthetic probe hit `/healthz` on the ingress controller itself, not on the checkout host, so it stayed green.

## Action items

| Item | Owner role | Status |
| --- | --- | --- |
| Chart unit test: Service selectors must match Pod template labels | platform-networking | Done |
| Synthetic probe per public host, not just the controller | observability | Done |
| Add "empty Endpoints" signal to the ingress 5xx runbook | platform-networking | Done |
