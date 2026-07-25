# Architecture

## Design goals

1. **Offline-first.** A laptop with no GPU, no network and no model downloads must still ingest, retrieve, answer (extractively), evaluate and serve MCP. Optional accelerators (Chroma, sentence-transformers, Ollama) plug in via `provider: auto` and degrade deterministically.
2. **Fail closed.** An unknown tool, an unparseable argument or a missing approval token is a deny. The model never sees a stack trace for a policy decision — it sees `ok: false` and a reason.
3. **Evidence before action.** The agent loop collects read-only evidence and proposes mutations; it does not execute them inside a turn.
4. **Measurable retrieval.** Every change to chunking, the analyzer or fusion is scored against `eval/golden_questions.yaml`.

## Data flow

```
corpus/*.md|csv
        │
        ▼
  loaders ──► Document (front matter → metadata)
        │
        ▼
  chunking (markdown_aware default)
        │
        ├──────────────► BM25Index (.data/index/bm25.json)
        │
        └─ embedder ──► VectorStore (Chroma or numpy)
                              │
question ──► HybridRetriever ─┤
                │             │
                ├─ BM25 top-k ┤
                ├─ vector top-k
                ├─ RRF / weighted fusion
                ├─ service-match boost
                └─ rerank (cross-encoder or lexical)
                              │
                              ▼
                         RagPipeline
                    (Ollama | extractive)
                              │
                              ▼
                    Answer + Citations + Audit
```

## Why hybrid

On an ops corpus the two retrievers fail differently:

| Query shape | BM25 | Dense |
| --- | --- | --- |
| `OOMKilled exit 137` | strong | weak (rare token) |
| `pods keep dying after cache warm` | weak | strong |
| `how do I fix payments-api CrashLoop` | medium | medium; reranker prefers the runbook over the RCA |

Reciprocal Rank Fusion combines them using only ranks, so an unbounded BM25 score never has to be calibrated against a bounded cosine similarity.

## MCP surface

Four servers, least privilege at the transport boundary:

| Server | Tools | Resources | Prompts |
| --- | --- | --- | --- |
| `knowledge` | `kb_search`, `kb_answer`, `kb_list_runbooks`, `triage_incident` | `kb://stats`, `kb://documents`, `runbook://{id}`, `audit://recent` | incident_triage, rca_draft, change_review, mttr_review |
| `kubernetes` | get/describe/logs/events/top/health + gated restart/scale | `k8s://policy` | incident_triage |
| `terraform` | fmt, validate, plan_summary, policy_check | `tf://policy` | change_review |
| `cicd` | list, status, gated trigger/rollback | `cicd://policy` | — |

`tf_apply` and `tf_destroy` are not tools. They are classified `forbidden` in policy and have no adapter method.

## Simulation

When `kubectl` / `terraform` / `GITHUB_TOKEN` are absent (or `COPILOT_SIMULATE=1`), adapters serve the fixture cluster and plan in `copilot.ops.simulation` / `fixtures/terraform/plan.json`. The fixture is the INC-2041 scenario: `payments-api` CrashLooping on OOMKilled after build `2024.11.3`. Retrieval, evidence and the RCA all describe the same failure, which is what makes the demo checkable.

## Confidence and abstention

`RagPipeline.confidence` blends a squashed top-score with query-term coverage of the top chunks. Below `agent.min_answer_confidence` the pipeline returns an abstention naming the closest material, rather than an invented procedure. An on-call tool that guesses kubectl flags is worse than one that says "write the runbook".
