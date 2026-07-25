---
title: INC-1760 ImagePullBackOff after registry GC
doc_type: rca
services: [payments-worker]
namespace: payments
severity: Sev-2
incident_id: INC-1760
date: 2024-07-22
---

# INC-1760 — ImagePullBackOff after registry GC

## Summary

A registry garbage-collection job deleted image tags older than 30 days that were still referenced by a long-lived CronJob. New pods for `payments-worker` failed with `manifest unknown`.

## Impact

- Duration: 38 minutes.
- Settlement retries delayed; no customer-visible payments outage because the API path was healthy.

## Root cause

Mutable tags without digests, combined with an aggressive GC retention policy. The CronJob kept asking for `payments-worker:stable`, whose underlying manifest had been deleted.

## Action items

| Item | Owner role | Status |
| --- | --- | --- |
| Pin CronJob and Deployment images by digest | platform-release | Done |
| GC retention extended to 90 days for tags referenced by live workloads | platform-release | Done |
| Pre-deploy check that the digest exists in the registry | platform-release | Open |
