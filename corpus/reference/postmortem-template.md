---
title: Blameless Postmortem Template
doc_type: reference
services: [platform]
owners: [platform-sre]
---

# Blameless Postmortem Template

## Required sections

1. Summary (what broke, how long, how bad).
2. Impact (user-visible and internal).
3. Timeline (UTC, factual, no commentary).
4. Root cause (the condition that, if absent, prevents the incident).
5. Contributing factors (everything that made detection or mitigation slower).
6. Detection gaps.
7. Action items with owner *roles* and due dates. Action items without owners are wishes.

## Rules

- No named blame. Systems and processes fail; people operate inside them.
- "Human error" is not a root cause. Name the missing guardrail.
- Every Sev-1 and Sev-2 produces an RCA within 5 business days.
- Action items are tracked; a reopen of the same signature with an open action item escalates to the platform director.
