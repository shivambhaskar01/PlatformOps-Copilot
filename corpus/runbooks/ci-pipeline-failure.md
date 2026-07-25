---
title: CI Pipeline Failure Triage
doc_type: runbook
services: [ci]
namespace: platform
severity: Sev-3
signatures: [pipeline failure, workflow failure]
owners: [platform-release]
---

# CI Pipeline Failure Triage

## Symptoms

- A GitHub Actions workflow concludes `failure`.
- Deploy to staging is blocked, or a rollback workflow itself is red.

## Immediate checks

1. Identify the failed job and the first error, not the last retry noise.
2. Classify: flaky test, broken build, missing secret, infrastructure (runner / registry), or a real product regression.
3. For deploy workflows: confirm whether a partial apply happened. A failed deploy that half-applied needs an explicit rollback, not a re-run.

## Mitigation

1. Flaky test: quarantine with an issue link; do not skip silently.
2. Missing secret / OIDC: fix in the secrets engine; re-run the workflow.
3. Product regression caught by e2e: do not re-run until the commit is reverted or fixed. Prefer `rollback.yml` targeting the last green artifact.
4. Never force-push over `main` to "clear" a red pipeline.

## Verification

- Re-run (or the fix commit) is green on the same workflow.
- Staging synthetic probes pass after any deploy or rollback.
