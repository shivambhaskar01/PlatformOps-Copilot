"""Retrieval evaluation harness.

A retrieval stack that cannot be measured will silently degrade. The harness
scores every golden question across BM25, vector, hybrid and hybrid+rerank and
reports hit@k / recall@k / MRR, with per-question diagnoses so a regression is
attributable to a specific failure mode (wrong doc_type priority, missing
identifier in the analyzer, etc.).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import yaml

from copilot.config import Settings, load_settings
from copilot.logging_setup import get_logger
from copilot.retrieval.hybrid import HybridRetriever, Method

_LOG = get_logger(__name__)


@dataclass
class GoldenQuestion:
    id: str
    question: str
    expected_doc_ids: list[str] = field(default_factory=list)
    expected_paths: list[str] = field(default_factory=list)
    expected_sections: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    notes: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> GoldenQuestion:
        return cls(
            id=str(payload["id"]),
            question=str(payload["question"]),
            expected_doc_ids=[str(x) for x in payload.get("expected_doc_ids") or []],
            expected_paths=[str(x).replace("\\", "/") for x in payload.get("expected_paths") or []],
            expected_sections=[str(x) for x in payload.get("expected_sections") or []],
            tags=[str(x) for x in payload.get("tags") or []],
            notes=str(payload.get("notes") or ""),
        )


@dataclass
class QuestionScore:
    question_id: str
    method: str
    hit_at: dict[int, bool]
    reciprocal_rank: float
    retrieved: list[dict[str, Any]]
    matched: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "method": self.method,
            "hit_at": {str(k): v for k, v in self.hit_at.items()},
            "reciprocal_rank": round(self.reciprocal_rank, 4),
            "matched": self.matched,
            "retrieved": self.retrieved,
        }


@dataclass
class MethodReport:
    method: str
    metrics: dict[str, float]
    questions: list[QuestionScore] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "metrics": {k: round(v, 4) for k, v in self.metrics.items()},
            "questions": [q.to_dict() for q in self.questions],
        }


@dataclass
class EvalReport:
    by_method: dict[str, MethodReport]
    duration_ms: int
    n_questions: int
    retriever_stats: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_questions": self.n_questions,
            "duration_ms": self.duration_ms,
            "retriever": self.retriever_stats,
            "methods": {name: report.to_dict() for name, report in self.by_method.items()},
        }

    def render(self) -> str:
        lines = [
            f"questions={self.n_questions}  elapsed={self.duration_ms} ms",
            f"retriever={self.retriever_stats}",
            "",
            f"{'method':<16} {'hit@1':>7} {'hit@3':>7} {'hit@5':>7} {'recall@5':>9} {'MRR':>7}",
            "-" * 60,
        ]
        for name, report in self.by_method.items():
            m = report.metrics
            recall = m.get("recall@5", m.get("recall@10", 0.0))
            lines.append(
                f"{name:<16} {m.get('hit@1', 0):7.3f} {m.get('hit@3', 0):7.3f} "
                f"{m.get('hit@5', 0):7.3f} {recall:9.3f} {m.get('mrr', 0):7.3f}"
            )
        hybrid = self.by_method.get("hybrid_rerank")
        if hybrid:
            misses = [q for q in hybrid.questions if not q.hit_at.get(5, False)]
            if misses:
                lines += ["", "misses @5 (hybrid_rerank):"]
                for miss in misses:
                    top = miss.retrieved[0]["path"] if miss.retrieved else "-"
                    lines.append(f"  - {miss.question_id}: top={top}")
        return "\n".join(lines)


def load_golden(path: Path) -> list[GoldenQuestion]:
    with path.open("r", encoding="utf-8") as fh:
        payload = yaml.safe_load(fh) or {}
    questions = payload.get("questions") if isinstance(payload, dict) else payload
    if not isinstance(questions, list):
        raise ValueError(f"golden set at {path} must be a list or a mapping with a 'questions' key")
    return [GoldenQuestion.from_dict(q) for q in questions]


def _matches(scored_path: str, scored_doc_id: str, scored_section: str, gold: GoldenQuestion) -> bool:
    path = scored_path.replace("\\", "/")
    if gold.expected_doc_ids and scored_doc_id in gold.expected_doc_ids:
        return True
    if gold.expected_paths and any(path.endswith(p) or p in path for p in gold.expected_paths):
        return True
    if gold.expected_sections and any(s.lower() in scored_section.lower() for s in gold.expected_sections):
        return True
    return False


def score_question(
    gold: GoldenQuestion,
    retriever: HybridRetriever,
    method: Method,
    k_values: Sequence[int],
) -> QuestionScore:
    max_k = max(k_values)
    result = retriever.retrieve(gold.question, method=method, top_k=max_k)
    matched_ranks: list[int] = []
    retrieved: list[dict[str, Any]] = []
    matched_ids: list[str] = []
    for rank, scored in enumerate(result.results, start=1):
        retrieved.append(
            {
                "rank": rank,
                "doc_id": scored.chunk.doc_id,
                "path": scored.chunk.source_path,
                "section": scored.chunk.section,
                "score": round(scored.score, 4),
            }
        )
        if _matches(scored.chunk.source_path, scored.chunk.doc_id, scored.chunk.section, gold):
            matched_ranks.append(rank)
            matched_ids.append(scored.chunk.doc_id)
    hit_at = {k: any(r <= k for r in matched_ranks) for k in k_values}
    reciprocal = 1.0 / matched_ranks[0] if matched_ranks else 0.0
    return QuestionScore(
        question_id=gold.id,
        method=method,
        hit_at=hit_at,
        reciprocal_rank=reciprocal,
        retrieved=retrieved,
        matched=matched_ids,
    )


def aggregate(scores: list[QuestionScore], k_values: Sequence[int], goldens: list[GoldenQuestion]) -> dict[str, float]:
    n = len(scores) or 1
    metrics: dict[str, float] = {f"hit@{k}": sum(1 for s in scores if s.hit_at.get(k)) / n for k in k_values}
    metrics["mrr"] = sum(s.reciprocal_rank for s in scores) / n
    gold_by_id = {g.id: g for g in goldens}
    target_k = 5 if 5 in k_values else max(k_values)
    recalls: list[float] = []
    for score in scores:
        gold = gold_by_id[score.question_id]
        expected_docs = set(gold.expected_doc_ids)
        expected_paths = set(gold.expected_paths)
        if not expected_docs and not expected_paths:
            continue
        found_docs: set[str] = set()
        found_paths: set[str] = set()
        for item in score.retrieved[:target_k]:
            if expected_docs and item["doc_id"] in expected_docs:
                found_docs.add(item["doc_id"])
            for path in expected_paths:
                if item["path"].endswith(path) or path in item["path"]:
                    found_paths.add(path)
        if expected_docs and expected_paths:
            # Count a hit toward either expectation set; average the two coverages.
            doc_cov = len(found_docs) / len(expected_docs)
            path_cov = len(found_paths) / len(expected_paths)
            recalls.append(max(doc_cov, path_cov))
        elif expected_docs:
            recalls.append(len(found_docs) / len(expected_docs))
        else:
            recalls.append(len(found_paths) / len(expected_paths))
    metrics[f"recall@{target_k}"] = sum(recalls) / len(recalls) if recalls else 0.0
    return metrics


def run_eval(
    settings: Settings | None = None,
    golden_set: str | Path | None = None,
    methods: Sequence[str] | None = None,
    retriever: HybridRetriever | None = None,
) -> EvalReport:
    settings = settings or load_settings()
    golden_path = Path(golden_set) if golden_set else settings.path("eval.golden_set", "eval/golden_questions.yaml")
    if not golden_path.is_absolute():
        golden_path = settings.root / golden_path
    goldens = load_golden(golden_path)
    k_values = [int(k) for k in settings.get("eval.k_values", [1, 3, 5, 10])]
    methods = list(methods or ["bm25", "vector", "hybrid", "hybrid_rerank"])
    retriever = retriever or HybridRetriever(settings)
    if not retriever.ready:
        raise RuntimeError("knowledge base is empty; run 'copilot ingest' before eval")

    started = time.perf_counter()
    by_method: dict[str, MethodReport] = {}
    for method in methods:
        scores = [score_question(g, retriever, method, k_values) for g in goldens]  # type: ignore[arg-type]
        by_method[method] = MethodReport(method=method, metrics=aggregate(scores, k_values, goldens), questions=scores)
        _LOG.info("%s: %s", method, by_method[method].metrics)
    return EvalReport(
        by_method=by_method,
        duration_ms=int((time.perf_counter() - started) * 1000),
        n_questions=len(goldens),
        retriever_stats=retriever.stats(),
    )
