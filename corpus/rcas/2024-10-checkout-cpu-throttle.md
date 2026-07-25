---
title: INC-1932 Checkout latency from CPU throttling
doc_type: rca
services: [checkout-web]
namespace: checkout
severity: Sev-3
incident_id: INC-1932
date: 2024-10-12
---

# INC-1932 — Checkout latency from CPU throttling

## Summary

`checkout-web` p99 climbed from 180ms to 2.4s during a marketing campaign. Pods were not near their CPU *request*, so the HPA did not scale; they were saturated against a low CPU *limit* and heavily throttled.

## Impact

- Duration: 1h 15m until the limit was raised.
- Conversion −7% during the window.
- No hard errors; pure latency.

## Root cause

CPU limit of `500m` on a Node.js service that bursts above one core under real traffic. CFS throttling inflated tail latency while average utilisation looked fine.

## Action items

| Item | Owner role | Status |
| --- | --- | --- |
| Raise checkout-web CPU limit to `1` via Terraform | platform-compute | Done |
| Dashboard: throttled seconds alongside RPS and p99 | observability | Done |
| Load-test gate that fails on throttled_seconds > threshold | platform-release | Open |
