"""CLI entrypoint: ``copilot <subcommand>``.

The CLI is the primary way to exercise the stack without an MCP client. Every
subcommand that touches infrastructure still goes through the policy engine, so
the behaviour you see here is the behaviour a Cursor/Claude client will see.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

from copilot import __version__
from copilot.config import load_settings, project_root, reset_config_cache
from copilot.logging_setup import configure_logging, get_logger

_LOG = get_logger(__name__)


def _json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


def _ensure_src_on_path() -> None:
    # Running as ``python -m copilot.cli`` from a checkout without an install.
    src = project_root() / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))


# --------------------------------------------------------------------------- commands
def cmd_ingest(args: argparse.Namespace) -> int:
    from copilot.ingest.pipeline import ingest

    settings = load_settings()
    report = ingest(settings=settings, reset=not args.no_reset)
    if args.json:
        _json(report.to_dict())
    else:
        print(report.render())
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from copilot.rag.pipeline import RagPipeline

    pipeline = RagPipeline()
    answer, retrieval = pipeline.answer(args.question, method=args.method, top_k=args.top_k)
    if args.json:
        _json({"answer": answer.to_dict(), "retrieval": retrieval.to_dict()})
        return 0
    print(answer.answer)
    print()
    print(f"confidence={answer.confidence:.2f}  generator={answer.generator}  method={retrieval.method}")
    if answer.citations:
        print("citations:")
        for i, c in enumerate(answer.citations, start=1):
            section = f" > {c.section}" if c.section else ""
            print(f"  [{i}] {c.title}{section} — {c.source_path} ({c.score:.3f})")
    if answer.warnings:
        for warning in answer.warnings:
            print(f"! {warning}", file=sys.stderr)
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    from copilot.retrieval.hybrid import HybridRetriever

    retriever = HybridRetriever()
    result = retriever.retrieve(args.query, method=args.method, top_k=args.top_k)
    if args.json:
        _json(result.to_dict())
        return 0
    print(f"method={result.method}  hits={len(result.results)}  timings_ms={result.timings_ms}")
    for i, scored in enumerate(result.results, start=1):
        section = f" > {scored.chunk.section}" if scored.chunk.section else ""
        print(f"\n[{i}] {scored.chunk.title}{section}  score={scored.score:.4f}  ({scored.source})")
        print(f"    {scored.chunk.source_path}")
        preview = " ".join(scored.chunk.text.split())
        print(f"    {preview[:220]}{'…' if len(preview) > 220 else ''}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    from copilot.retrieval.hybrid import HybridRetriever

    retriever = HybridRetriever()
    methods = ["bm25", "vector", "hybrid", "hybrid_rerank"]
    rows = []
    for method in methods:
        result = retriever.retrieve(args.query, method=method, top_k=args.top_k)  # type: ignore[arg-type]
        top = result.results[0] if result.results else None
        rows.append(
            {
                "method": method,
                "hits": len(result.results),
                "top_title": top.chunk.title if top else None,
                "top_section": top.chunk.section if top else None,
                "top_score": round(top.score, 4) if top else None,
                "top_path": top.chunk.source_path if top else None,
                "timings_ms": result.timings_ms,
            }
        )
    if args.json:
        _json({"query": args.query, "comparisons": rows})
        return 0
    print(f"query: {args.query}\n")
    print(f"{'method':<16} {'top':<40} {'score':>8}  timings")
    print("-" * 90)
    for row in rows:
        title = (row["top_title"] or "-")[:40]
        print(f"{row['method']:<16} {title:<40} {str(row['top_score']):>8}  {row['timings_ms']}")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    from copilot.agent.orchestrator import Orchestrator

    run = Orchestrator().run(args.alert, collect_evidence=not args.no_evidence)
    if args.json:
        _json(run.to_dict())
        return 0
    print(run.render())
    print(f"\nelapsed={run.duration_ms} ms")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from copilot.eval.harness import run_eval

    report = run_eval(golden_set=args.golden, methods=args.methods.split(",") if args.methods else None)
    if args.json:
        _json(report.to_dict())
    else:
        print(report.render())
    out = Path(args.out) if args.out else load_settings().path("eval.report_dir", "reports") / "latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    print(f"\nreport written to {out}")
    # Non-zero exit when hybrid_rerank hit@5 falls below the floor: keeps CI honest.
    floor = float(args.min_hit_at_5)
    hybrid = report.by_method.get("hybrid_rerank") or next(iter(report.by_method.values()), None)
    if hybrid and hybrid.metrics.get("hit@5", 0.0) < floor:
        print(f"FAIL: hybrid_rerank hit@5={hybrid.metrics.get('hit@5', 0):.3f} < {floor}", file=sys.stderr)
        return 2
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    from copilot.guardrails.audit import AuditLog

    log = AuditLog()
    if args.verify:
        result = log.verify()
        _json(result.to_dict()) if args.json else print(
            f"ok={result.ok} records={result.records} first_bad_line={result.first_bad_line} detail={result.detail}"
        )
        return 0 if result.ok else 1
    records = log.tail(args.tail)
    if args.json:
        _json(records)
        return 0
    for record in records:
        print(f"{record.get('ts')}  {record.get('event'):<16}  {record.get('hash', '')[:12]}")
        payload = record.get("payload") or {}
        if "tool" in payload:
            decision = (payload.get("decision") or {})
            print(f"    tool={payload['tool']} allowed={decision.get('allowed')} rule={decision.get('rule')}")
        elif "question" in payload:
            print(f"    q={payload['question'][:80]!r} confidence={payload.get('confidence')}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    servers = {
        "knowledge": "copilot.mcp_servers.knowledge",
        "kubernetes": "copilot.mcp_servers.kubernetes_server",
        "terraform": "copilot.mcp_servers.terraform_server",
        "cicd": "copilot.mcp_servers.cicd_server",
    }
    module_name = servers[args.server]
    module = __import__(module_name, fromlist=["build", "serve"])
    from copilot.mcp_servers.common import serve as _serve

    _serve(module.build(), transport=args.transport)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from copilot.guardrails.audit import AuditLog
    from copilot.guardrails.policy import PolicyEngine
    from copilot.llm.ollama_client import get_llm
    from copilot.ops.runner import binary_available
    from copilot.retrieval.hybrid import HybridRetriever

    settings = load_settings()
    retriever = HybridRetriever(settings)
    llm = get_llm(settings)
    policy = PolicyEngine()
    audit = AuditLog(settings=settings)
    verification = audit.verify()
    payload = {
        "version": __version__,
        "root": str(settings.root),
        "mode": policy.mode.value,
        "simulate": {
            "override": settings.simulate_override,
            "kubectl": binary_available("kubectl"),
            "terraform": binary_available("terraform"),
            "github_token": bool(os.environ.get("GITHUB_TOKEN")),
        },
        "retrieval": retriever.stats(),
        "llm": {"name": llm.name, "available": bool(getattr(llm, "available", False))},
        "audit": verification.to_dict(),
        "policy_tools": sorted((policy.policy.get("tools") or {}).keys()),
    }
    if args.json:
        _json(payload)
        return 0
    print(f"Platform Ops Copilot {__version__}")
    print(f"root          : {payload['root']}")
    print(f"mode          : {payload['mode']}")
    print(f"retrieval     : bm25={payload['retrieval']['bm25_chunks']}  "
          f"vector={payload['retrieval']['vector_chunks']} ({payload['retrieval']['vector_store']})  "
          f"embedder={payload['retrieval']['embedder']}  reranker={payload['retrieval']['reranker']}")
    print(f"llm           : {payload['llm']['name']} available={payload['llm']['available']}")
    print(f"binaries      : kubectl={payload['simulate']['kubectl']} terraform={payload['simulate']['terraform']}")
    print(f"audit chain   : ok={verification.ok} records={verification.records}")
    return 0


# --------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copilot",
        description="Platform Ops Copilot — hybrid RAG + policy-guarded MCP for Kubernetes, Terraform and CI/CD.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="DEBUG logging on stderr")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help="Load the corpus, chunk it, build BM25 and vector indexes")
    p.add_argument("--no-reset", action="store_true", help="Append to the vector store instead of rebuilding")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("ask", help="Grounded answer with citations")
    p.add_argument("question")
    p.add_argument("--method", default="hybrid_rerank", choices=["bm25", "vector", "hybrid", "hybrid_rerank"])
    p.add_argument("--top-k", type=int, default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("search", help="Retrieve passages without generating an answer")
    p.add_argument("query")
    p.add_argument("--method", default="hybrid_rerank", choices=["bm25", "vector", "hybrid", "hybrid_rerank"])
    p.add_argument("--top-k", type=int, default=8)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("compare", help="Side-by-side BM25 vs vector vs hybrid vs rerank")
    p.add_argument("query")
    p.add_argument("--top-k", type=int, default=1)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("triage", help="Classify an alert, collect evidence, answer, propose actions")
    p.add_argument("alert")
    p.add_argument("--no-evidence", action="store_true", help="Skip live tool calls; retrieval only")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_triage)

    p = sub.add_parser("eval", help="Run the golden-set retrieval evaluation")
    p.add_argument("--golden", default=None, help="Path to golden_questions.yaml")
    p.add_argument("--methods", default="bm25,vector,hybrid,hybrid_rerank")
    p.add_argument("--out", default=None)
    p.add_argument("--min-hit-at-5", type=float, default=0.7, help="CI gate on hybrid_rerank hit@5")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("audit", help="Inspect or verify the hash-chained audit log")
    p.add_argument("--tail", type=int, default=20)
    p.add_argument("--verify", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("serve", help="Start an MCP server over stdio (or streamable-http)")
    p.add_argument("server", choices=["knowledge", "kubernetes", "terraform", "cicd"])
    p.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("status", help="Show mode, index sizes, LLM and binary availability")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_src_on_path()
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging("DEBUG" if getattr(args, "verbose", False) else None)
    # Honour COPILOT_HOME overrides that arrive after process start (tests).
    reset_config_cache()
    func: Callable[[argparse.Namespace], int] = args.func
    try:
        return func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _LOG.error("%s: %s", type(exc).__name__, exc)
        if os.environ.get("COPILOT_DEBUG"):
            raise
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
