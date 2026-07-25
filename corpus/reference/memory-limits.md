---
title: Memory Limit Guidance for JVM and Go Services
doc_type: reference
services: [payments-api, payments-worker]
owners: [platform-compute]
---

# Memory Limit Guidance for JVM and Go Services

## Rules of thumb

- Working set should sit at 60–70% of the limit under steady peak. Headroom absorbs GC / allocator spikes.
- A limit cut that is not backed by a measured working-set reduction is a regression waiting to happen.
- Cache expansions must ship with a limit review in the same change request.

## Signals that the limit is wrong

- Recurring `OOMKilled` with exit 137.
- Working set > 90% of limit for > 5 minutes.
- GC thrashing (JVM) or rising allocation rate without rising request rate (Go).

## Coupling with autoscaling

HPA on CPU will not save an OOM. Memory-based HPA is a backstop, not a substitute for a correct limit. Prefer fixing the limit and the cache bound; use memory HPA only for known bursty workloads with a documented ceiling.
