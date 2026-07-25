---
title: Secret Rotation Outage
doc_type: runbook
services: []
namespace: platform
severity: Sev-1
signatures: [Unauthorized, authentication failed, invalid token]
owners: [platform-security]
---

# Secret Rotation Outage

## Symptoms

- Sudden authentication failures across one or more services after a scheduled rotation.
- Pods may be Ready while every request they make upstream returns 401/403.

## Immediate checks

1. Confirm the rotation event in the secrets manager audit log and the time it landed in the cluster.
2. Confirm whether the workload remounted the secret (`kubectl get pod -o yaml` → volume mount timestamps) or is still using a cached value.
3. Confirm the new secret works with a single out-of-band probe before rolling anything.

## Mitigation

1. If the new secret is wrong: roll back the secret version in the secrets manager; let external-secrets reconcile. Do not paste the old value into a live Secret object.
2. If the new secret is right but pods have not refreshed: rolling restart of the Deployment *after* confirming the Secret object has the new data.
3. Rotate any credential that was logged or pasted during the incident; treat it as exposed.

## Verification

- Error rate for authentication failures back under baseline.
- One successful end-to-end request per affected service.
- Rotation runbook updated if the refresh delay exceeded the documented RTO.
