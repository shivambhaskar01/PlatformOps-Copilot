#!/usr/bin/env python3
"""End-to-end demo of the INC-2041 scenario.

Runs without kubectl, terraform, Ollama or network access. Prints the same
artifacts an MCP client would see: retrieval hits, grounded answer, simulated
cluster evidence, policy-blocked mutation proposals, and a Terraform plan that
the policy engine grades as block.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("COPILOT_HOME", str(ROOT))
os.environ.setdefault("COPILOT_SIMULATE", "1")
os.environ.setdefault("COPILOT_MODE", "read_only")
os.environ.setdefault("COPILOT_OFFLINE", "1")
os.environ.setdefault("COPILOT_EMBED_PROVIDER", "hashing")
os.environ.setdefault("COPILOT_VECTOR_PROVIDER", "numpy")
os.environ.setdefault("COPILOT_RERANK_PROVIDER", "lexical")
os.environ.setdefault("COPILOT_LLM_PROVIDER", "extractive")


def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def main() -> int:
    from copilot.config import reset_config_cache
    from copilot.ingest.pipeline import ingest
    from copilot.agent.orchestrator import Orchestrator
    from copilot.ops.terraform import TerraformOps
    from copilot.guardrails.policy import PolicyEngine
    from copilot.guardrails.audit import AuditLog
    from copilot.retrieval.hybrid import HybridRetriever

    reset_config_cache()

    hr("1. Ingest corpus")
    report = ingest(reset=True)
    print(report.render())

    hr("2. Compare retrievers on the OOM query")
    retriever = HybridRetriever()
    query = "payments-api pods OOMKilled CrashLoopBackOff exit 137"
    for method in ("bm25", "vector", "hybrid", "hybrid_rerank"):
        result = retriever.retrieve(query, method=method, top_k=1)  # type: ignore[arg-type]
        top = result.results[0] if result.results else None
        label = f"{top.chunk.title} > {top.chunk.section}" if top and top.chunk.section else (top.chunk.title if top else "-")
        print(f"  {method:<16} {label}  ({(top.score if top else 0):.3f})")

    hr("3. Agent triage (read-only evidence + proposed actions)")
    run = Orchestrator().run(
        "ALERT: payments-api in namespace payments is CrashLoopBackOff with OOMKilled exit 137. "
        "Settlement error budget burning."
    )
    print(run.render())

    hr("4. Terraform policy check on the fixture plan")
    tf = TerraformOps(policy=PolicyEngine(mode="read_only"))
    check = tf.policy_check(directory="terraform", workspace="dev")
    print(json.dumps(check.output, indent=2, default=str)[:2000])

    hr("5. Audit chain verification")
    verification = AuditLog().verify()
    print(json.dumps(verification.to_dict(), indent=2))

    hr("Done")
    print("Next: point Cursor at config/mcp.cursor.json and call triage_incident.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
