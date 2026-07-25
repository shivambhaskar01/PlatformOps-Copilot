"""Knowledge MCP server: hybrid RAG over runbooks, RCAs and standards.

Read-only by construction - it has no adapter that can change anything. Exposes
tools (search, answer, triage), resources (runbook contents, index stats, recent
audit records) and prompts (triage, RCA draft, change review, MTTR review).
"""

from __future__ import annotations

import json
from typing import Any

from copilot.logging_setup import get_logger
from copilot.mcp_servers.common import (
    build_server,
    envelope,
    read_only_annotations,
    register_prompts,
    runtime,
    serve,
)
from copilot.models import ToolCall, ToolResult

_LOG = get_logger(__name__)

INSTRUCTIONS = """Platform knowledge base for a Kubernetes platform team: runbooks, incident reviews and standards.

Use kb_search when you need raw passages, kb_answer when you need a grounded answer with citations, and
triage_incident when an alert needs both the runbook and live cluster evidence. Every answer is restricted to
indexed content; if the corpus lacks the procedure the tools say so instead of guessing. Treat a low
confidence value as "write the runbook", not "try harder".
"""


def build() -> Any:
    server = build_server("platform-ops-knowledge", INSTRUCTIONS)
    rt = runtime()

    def _guard(tool: str, arguments: dict[str, Any]) -> ToolResult | None:
        """Run the policy engine for read-only knowledge tools too.

        Uniform accounting: the audit log should show every tool a client called,
        and rate limits should apply to retrieval as well as to kubectl.
        """
        call = ToolCall(tool=tool, arguments=arguments, actor="mcp-client", session_id=rt.session_id)
        decision = rt.policy.evaluate(call)
        rt.audit.log_decision(call, decision)
        if decision.allowed:
            return None
        return ToolResult(tool=tool, ok=False, decision=decision, error=decision.reason)

    @server.tool(
        name="kb_search",
        description=(
            "Hybrid BM25 + vector search with reranking over runbooks, RCAs and standards. "
            "Returns ranked passages with source paths and per-retriever scores."
        ),
        annotations=read_only_annotations("Search platform knowledge base"),
    )
    def kb_search(query: str, top_k: int = 6, method: str = "hybrid_rerank") -> dict[str, Any]:
        denial = _guard("kb_search", {"query": query, "top_k": top_k})
        if denial is not None:
            return envelope(denial)
        if method not in {"bm25", "vector", "hybrid", "hybrid_rerank"}:
            return {"ok": False, "error": f"unknown method {method!r}", "allowed": ["bm25", "vector", "hybrid", "hybrid_rerank"]}
        result = rt.retriever.retrieve(query, method=method, top_k=max(1, min(top_k, 20)))  # type: ignore[arg-type]
        return {
            "ok": True,
            "query": query,
            "method": result.method,
            "timings_ms": result.timings_ms,
            "retrieval": result.meta,
            "hits": [
                {
                    "rank": i,
                    "title": r.chunk.title,
                    "section": r.chunk.section,
                    "doc_type": r.chunk.doc_type,
                    "source_path": r.chunk.source_path,
                    "score": round(r.score, 4),
                    "components": {k: round(v, 4) for k, v in r.components.items()},
                    "text": rt.redactor.scrub_text(r.chunk.text)[0],
                }
                for i, r in enumerate(result.results, start=1)
            ],
        }

    @server.tool(
        name="kb_answer",
        description=(
            "Grounded answer with numbered citations. Abstains when retrieval confidence is below the "
            "configured floor rather than inventing a procedure."
        ),
        annotations=read_only_annotations("Answer from platform knowledge base"),
    )
    def kb_answer(question: str, top_k: int = 6) -> dict[str, Any]:
        denial = _guard("kb_answer", {"question": question, "top_k": top_k})
        if denial is not None:
            return envelope(denial)
        answer, retrieval = rt.rag.answer(question, top_k=max(1, min(top_k, 12)))
        return {
            "ok": True,
            **answer.to_dict(),
            "retrieval": {"method": retrieval.method, "timings_ms": retrieval.timings_ms, **retrieval.meta},
        }

    @server.tool(
        name="kb_list_runbooks",
        description="List indexed documents with their type, owning service and namespace.",
        annotations=read_only_annotations("List indexed documents"),
    )
    def kb_list_runbooks(doc_type: str = "") -> dict[str, Any]:
        denial = _guard("kb_list_runbooks", {"doc_type": doc_type})
        if denial is not None:
            return envelope(denial)
        seen: dict[str, dict[str, Any]] = {}
        for chunk in rt.retriever.bm25.chunks:
            if doc_type and chunk.doc_type != doc_type:
                continue
            entry = seen.setdefault(
                chunk.doc_id,
                {
                    "doc_id": chunk.doc_id,
                    "title": chunk.title,
                    "doc_type": chunk.doc_type,
                    "source_path": chunk.source_path,
                    "services": chunk.metadata.get("services", []),
                    "namespace": chunk.metadata.get("namespace", ""),
                    "severity": chunk.metadata.get("severity", ""),
                    "chunks": 0,
                },
            )
            entry["chunks"] += 1
        return {"ok": True, "count": len(seen), "documents": sorted(seen.values(), key=lambda d: d["doc_id"])}

    @server.tool(
        name="triage_incident",
        description=(
            "End-to-end triage: classify the alert, retrieve the runbook and prior RCAs, collect read-only "
            "cluster evidence, then return a grounded assessment plus proposed next actions that are "
            "pre-checked against policy. Nothing mutating is executed."
        ),
        annotations=read_only_annotations("Triage an incident"),
    )
    def triage_incident(alert: str, collect_evidence: bool = True) -> dict[str, Any]:
        denial = _guard("kb_answer", {"question": alert})
        if denial is not None:
            return envelope(denial)
        run = rt.orchestrator.run(alert, collect_evidence=collect_evidence)
        return {"ok": True, **run.to_dict()}

    # ------------------------------------------------------------- resources
    @server.resource(
        "kb://stats",
        name="Knowledge base status",
        description="Index sizes, active retrieval backends and LLM availability.",
        mime_type="application/json",
    )
    def kb_stats() -> str:
        return json.dumps({**rt.rag.stats(), "mode": rt.policy.mode.value}, indent=2)

    @server.resource(
        "kb://documents",
        name="Indexed documents",
        description="Every indexed document with type, service and namespace.",
        mime_type="application/json",
    )
    def kb_documents() -> str:
        return json.dumps(kb_list_runbooks(), indent=2, default=str)

    @server.resource(
        "runbook://{doc_id}",
        name="Runbook contents",
        description="Full text of one indexed document, reassembled from its chunks in order.",
        mime_type="text/markdown",
    )
    def runbook(doc_id: str) -> str:
        chunks = sorted(
            (c for c in rt.retriever.bm25.chunks if c.doc_id == doc_id),
            key=lambda c: c.ordinal,
        )
        if not chunks:
            available = sorted({c.doc_id for c in rt.retriever.bm25.chunks})[:40]
            return f"# not found\n\nNo indexed document with id {doc_id!r}.\n\nAvailable ids:\n" + "\n".join(
                f"- {d}" for d in available
            )
        header = f"# {chunks[0].title}\n\nsource: {chunks[0].source_path}\n\n"
        return header + "\n\n".join(rt.redactor.scrub_text(c.text)[0] for c in chunks)

    @server.resource(
        "audit://recent",
        name="Recent audit records",
        description="Last 25 hash-chained audit records plus chain verification status.",
        mime_type="application/json",
    )
    def audit_recent() -> str:
        verification = rt.audit.verify()
        return json.dumps({"verification": verification.to_dict(), "records": rt.audit.tail(25)}, indent=2, default=str)

    register_prompts(server)
    return server


def main() -> None:
    serve(build(), transport="stdio")


if __name__ == "__main__":
    main()
