# Guardrails

## Threat model

An MCP client is an untrusted agent with a fluent language model behind it. It will eventually:

- call a tool that was never intended for it,
- pass a namespace / workspace / repo outside the blast-radius budget,
- invent a reason string that does not reference a change record,
- ask for `terraform apply`,
- echo a secret it saw in a log line back into another prompt.

The policy engine is the control plane for all of that. Adapters never see a raw request — they see a `Decision`.

## Enforcement order

Fail closed at the first deny:

1. **Mode** — `read_only` refuses every mutating tool.
2. **Tool allowlist** — unknown name → deny. `tf_apply` / `tf_destroy` are `forbidden` even in `break_glass`.
3. **Argument rules** — namespace / workspace / repo / ref / workflow allowlists; replica and log-line bounds; path traversal rejected.
4. **Approval** — mutating tools need `COPILOT_APPROVAL_TOKEN` via HMAC compare, a reason ≥ N chars, and an `INC|CHG|JIRA|OPS-\\d+` reference.
5. **Rate limit** — per-tool and per-session sliding windows.
6. **Dry-run** — mutations execute with `--dry-run` / no-dispatch unless `confirm=true` in `guarded` or `break_glass`.

Every decision (allow or deny) is appended to the audit log before the adapter runs.

## Modes

| Mode | Read tools | Mutating tools |
| --- | --- | --- |
| `read_only` (default) | allowed | denied |
| `guarded` | allowed | allowed with token + reason; dry-run unless confirm |
| `break_glass` | allowed | same gate; also required for production CI/CD environments |

Set via `COPILOT_MODE` or `config/policy.yaml` → `default_mode`.

## Secret redaction

`Redactor` runs on every tool output and every LLM prompt. Patterns live in policy so a platform team can extend them without a release. Dict keys whose names look sensitive (`password`, `token`, `secret`, …) are masked wholesale even when the value itself matches no regex.

## Audit log

`.data/audit/audit.jsonl` is a hash chain:

```
hash_i = sha256( prev_hash_{i-1}  ||  canonical_json(record_without_hash) )
```

`copilot audit --verify` walks the chain. Editing or deleting any line fails verification for that line and every successor. Records are redacted before write, so the audit trail is not itself a secret store.

## What is intentionally impossible

- Applying or destroying Terraform from an agent.
- Targeting `kube-system`, `vault`, or any denied namespace.
- Targeting the `prod` / `production` Terraform workspace.
- Dispatching a workflow that is not on the allowlist.
- Opening a mutating call without a change/incident id in the reason.

If a capability is missing, that is the design. Add it by changing policy *and* adapter *and* tests — never by asking the model to "just be careful".
