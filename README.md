# Platform Ops Copilot

Agentic platform-operations assistant: **hybrid RAG** (BM25 + dense vectors + reranking) over runbooks and RCAs, exposed to any MCP-capable client alongside **policy-guarded** Kubernetes, Terraform and CI/CD tools.


| Capability | What you get |
| --- | --- |
| Hybrid retrieval | Hand-rolled BM25 + embeddings (sentence-transformers / Ollama / hashing fallback) + Chroma or numpy vector store + RRF fusion + lexical/cross-encoder rerank |
| Grounded answers | Citations required; abstains below a confidence floor; extractive fallback when no LLM is reachable |
| MCP servers | Four servers (`knowledge`, `kubernetes`, `terraform`, `cicd`) with tools, resources and prompts |
| Guardrails | Mode (`read_only` / `guarded` / `break_glass`), allowlists, approval tokens, dry-run defaults, secret redaction, hash-chained audit log |
| Agent loop | Intent → retrieve → read-only evidence → grounded answer → proposed (not executed) mutations |
| Eval harness | Golden-set hit@k / MRR across BM25 vs vector vs hybrid vs rerank |

## Architecture

```
                    ┌─────────────────────────────────────────┐
                    │  MCP client (Cursor / Claude / custom)  │
                    └───────────────┬─────────────────────────┘
                                    │ stdio / streamable-http
          ┌─────────────────────────┼─────────────────────────┐
          ▼                         ▼                         ▼
   knowledge server          kubernetes server           terraform / cicd
   kb_search/answer          get/describe/logs            fmt/validate/
   triage_incident           deploy_health                plan/policy
   runbook:// resources      rollout/scale (gated)        trigger/rollback
          │                         │                         │
          └─────────────┬───────────┴─────────────┬───────────┘
                        ▼                         ▼
              ┌──────────────────┐      ┌──────────────────┐
              │  RagPipeline     │      │  PolicyEngine    │
              │  HybridRetriever │      │  Redactor        │
              │  Ollama/extract  │      │  AuditLog (hash) │
              └────────┬─────────┘      └────────┬─────────┘
                       ▼                         ▼
              BM25 + Vector Store         kubectl / terraform / GitHub API
              corpus/runbooks|rcas        (or deterministic fixtures)
```

See [docs/architecture.md](docs/architecture.md) and [docs/guardrails.md](docs/guardrails.md).

## Quick start

```bash
python -m venv .venv
# Windows
.\.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -e .
pip install -r requirements.txt

# Build indexes over the bundled corpus (works fully offline).
copilot ingest

# Grounded answer with citations.
copilot ask "payments-api pods are OOMKilled with exit 137"

# Side-by-side retrievers.
copilot compare "checkout p99 high and HPA not scaling"

# Full agent turn: classify, retrieve, collect simulated evidence, propose actions.
copilot triage "ALERT: payments-api in payments CrashLoopBackOff OOMKilled"

# Retrieval quality gate.
copilot eval

copilot status
```

Optional: start [Ollama](https://ollama.com), `ollama pull llama3.1:8b` and `ollama pull nomic-embed-text`, then unset `COPILOT_SIMULATE` / set `COPILOT_LLM_PROVIDER=ollama` for synthesised answers. Without Ollama the extractive generator still produces cited answers from retrieved text.

## MCP client configuration

Point Cursor / Claude Desktop at the servers (stdio). Example Cursor `mcp.json`:

```json
{
  "mcpServers": {
    "platform-ops-knowledge": {
      "command": "python",
      "args": ["-m", "copilot.mcp_servers.knowledge"],
      "env": {
        "COPILOT_HOME": "C:/Users/you/Documents/repo/Cypher",
        "COPILOT_MODE": "read_only",
        "COPILOT_SIMULATE": "1"
      }
    },
    "platform-ops-kubernetes": {
      "command": "python",
      "args": ["-m", "copilot.mcp_servers.kubernetes_server"],
      "env": {
        "COPILOT_HOME": "C:/Users/you/Documents/repo/Cypher",
        "COPILOT_MODE": "read_only",
        "COPILOT_SIMULATE": "1"
      }
    },
    "platform-ops-terraform": {
      "command": "python",
      "args": ["-m", "copilot.mcp_servers.terraform_server"],
      "env": { "COPILOT_HOME": "C:/Users/you/Documents/repo/Cypher", "COPILOT_SIMULATE": "1" }
    },
    "platform-ops-cicd": {
      "command": "python",
      "args": ["-m", "copilot.mcp_servers.cicd_server"],
      "env": { "COPILOT_HOME": "C:/Users/you/Documents/repo/Cypher", "COPILOT_SIMULATE": "1" }
    }
  }
}
```

Ready-to-copy files live in [`config/mcp.cursor.json`](config/mcp.cursor.json) and [`config/mcp.claude-desktop.json`](config/mcp.claude-desktop.json). Details: [docs/mcp-clients.md](docs/mcp-clients.md).

## Guardrails in one paragraph

Default mode is `read_only`. Mutating tools (`k8s_rollout_restart`, `k8s_scale_deployment`, `cicd_trigger_workflow`, `cicd_rollback_release`) require `COPILOT_MODE=guarded`, a matching `COPILOT_APPROVAL_TOKEN`, a reason that references an `INC-`/`CHG-` id, and `confirm=true` to leave dry-run. `tf_apply` / `tf_destroy` are classified `forbidden` and have no implementation. kube-system and production workspaces are denied. Every decision is appended to a hash-chained audit log; `copilot audit --verify` detects tampering.

## Project layout

```
src/copilot/
  ingest/          loaders + chunking + index build
  retrieval/       BM25, TF-IDF, embeddings, vector store, hybrid, rerank
  rag/             grounded answer pipeline
  llm/             Ollama client + prompt templates
  guardrails/      policy, redaction, audit
  ops/             kubernetes / terraform / cicd adapters (+ fixtures)
  agent/           orchestrator (intent → evidence → answer → plan)
  mcp_servers/     four FastMCP servers
  eval/            golden-set harness
  cli.py           copilot entrypoint
corpus/            runbooks, RCAs, reference standards, incident CSV
config/            settings.yaml, policy.yaml, MCP client configs
eval/              golden_questions.yaml
terraform/         illustrative module for the change-review demo
fixtures/          deterministic plan + cluster state
```

## Resume line this repo justifies

> **Platform Ops Copilot (Agentic AI, MCP + RAG):** Extended Kubernetes Incident Copilot with hybrid RAG over runbooks and RCAs using BM25, ChromaDB, and reranking, plus MCP servers for Terraform checks, Kubernetes ops, and CI/CD triggers under audited guardrails to speed RCA and cut MTTR.

| Claim | Evidence in this repo |
| --- | --- |
| Hybrid RAG over runbooks/RCAs | `corpus/`, `copilot.retrieval`, `copilot.rag` |
| BM25 | `retrieval/bm25.py` (Okapi, from scratch) |
| ChromaDB | `retrieval/vector_store.py` (auto; numpy fallback) |
| Reranking | `retrieval/rerank.py` |
| MCP servers | `mcp_servers/*` (tools + resources + prompts) |
| Terraform checks | `ops/terraform.py` + `tf_policy_check` |
| Kubernetes ops | `ops/kubernetes.py` |
| CI/CD triggers | `ops/cicd.py` |
| Audited guardrails | `guardrails/*`, `config/policy.yaml` |
| Speed RCA / cut MTTR | agent loop returns runbook + live evidence + pre-authorised next action in one turn |

## Development

```bash
pip install -e ".[dev]"
pytest
copilot eval --min-hit-at-5 0.7
```

## License

MIT. See [LICENSE](LICENSE).
