"""Reranking.

Fusion gives a good candidate set but a poor final order: BM25 rewards rare-term
overlap and dense retrieval rewards topical similarity, neither of which knows
that "Rollback" is the section an operator asked for. A reranker scores each
(query, chunk) pair jointly.

* ``cross_encoder`` - a real cross-attention model, best accuracy, needs the
  ``embeddings`` extra and a model download.
* ``lexical``       - transparent feature-based scorer used when the model is
  unavailable: query-term coverage, phrase hits, heading match, term proximity
  and a document-type prior. Explainable and fast, which is worth a lot when a
  reranker silently demotes the correct runbook.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from copilot.config import Settings, load_settings
from copilot.logging_setup import get_logger
from copilot.models import ScoredChunk
from copilot.retrieval.tokenizer import tokenize

_LOG = get_logger(__name__)

_REMEDIATION_INTENT = re.compile(
    r"\b(fix|resolve|remediate|mitigat\w*|rollback|roll back|restart|scale|how do i|steps?|runbook|recover)\b",
    re.IGNORECASE,
)
_CAUSE_INTENT = re.compile(
    r"\b(why|root cause|rca|caused|postmortem|post-mortem|happened|impact)\b", re.IGNORECASE
)


class Reranker(Protocol):
    name: str

    def rerank(self, query: str, candidates: Sequence[ScoredChunk], top_k: int) -> list[ScoredChunk]: ...


@dataclass(slots=True)
class LexicalReranker:
    """Feature-based reranker. Every component is inspectable in ``components``."""

    name: str = "lexical"

    def _features(self, query: str, candidate: ScoredChunk) -> dict[str, float]:
        q_terms = tokenize(query)
        if not q_terms:
            return {"coverage": 0.0, "phrase": 0.0, "heading": 0.0, "proximity": 0.0, "type_prior": 0.0}
        q_unique = set(q_terms)
        chunk = candidate.chunk
        c_terms = tokenize(chunk.text)
        c_set = set(c_terms)

        coverage = len(q_unique & c_set) / len(q_unique)

        # Longest contiguous run of query terms found in the chunk: a proxy for
        # phrase match without building positional indexes.
        best_run = 0
        run = 0
        for term in c_terms:
            run = run + 1 if term in q_unique else 0
            best_run = max(best_run, run)
        phrase = min(best_run / max(len(q_unique), 1), 1.0)

        heading_text = f"{chunk.title} {chunk.section}"
        h_set = set(tokenize(heading_text))
        heading = len(q_unique & h_set) / len(q_unique)

        # Density of query terms in the best 40-token window.
        proximity = 0.0
        if c_terms:
            window = 40
            hits = [1 if t in q_unique else 0 for t in c_terms]
            prefix = [0]
            for h in hits:
                prefix.append(prefix[-1] + h)
            best = 0
            for start in range(0, max(len(hits) - window + 1, 1)):
                end = min(start + window, len(hits))
                best = max(best, prefix[end] - prefix[start])
            proximity = min(best / min(window, max(len(q_unique), 1)) / 2.0, 1.0)

        type_prior = 0.0
        if _REMEDIATION_INTENT.search(query):
            type_prior += 0.6 if chunk.doc_type == "runbook" else 0.0
            if chunk.section and re.search(r"(mitigat|rollback|remediat|resolution|steps|procedure)", chunk.section, re.I):
                type_prior += 0.4
        if _CAUSE_INTENT.search(query):
            type_prior += 0.6 if chunk.doc_type == "rca" else 0.0
            if chunk.section and re.search(r"(root cause|contributing|timeline|impact)", chunk.section, re.I):
                type_prior += 0.4
        type_prior = min(type_prior, 1.0)

        return {
            "coverage": coverage,
            "phrase": phrase,
            "heading": heading,
            "proximity": proximity,
            "type_prior": type_prior,
        }

    def rerank(self, query: str, candidates: Sequence[ScoredChunk], top_k: int) -> list[ScoredChunk]:
        if not candidates:
            return []
        weights = {"coverage": 0.42, "phrase": 0.14, "heading": 0.18, "proximity": 0.12, "type_prior": 0.14}
        # Retained fusion rank keeps the reranker from discarding upstream signal.
        n = len(candidates)
        out: list[ScoredChunk] = []
        for position, candidate in enumerate(candidates):
            features = self._features(query, candidate)
            score = sum(weights[k] * v for k, v in features.items())
            prior = 1.0 - (position / max(n, 1)) * 0.5
            final = 0.8 * score + 0.2 * prior
            out.append(
                ScoredChunk(
                    chunk=candidate.chunk,
                    score=final,
                    source="rerank",
                    components={**candidate.components, **features, "fusion_rank": float(position + 1)},
                )
            )
        out.sort(key=lambda sc: -sc.score)
        return out[:top_k]


class CrossEncoderReranker:
    name = "cross_encoder"

    def __init__(self, model: str) -> None:
        from sentence_transformers import CrossEncoder  # type: ignore import-not-found

        self.model_name = model
        self._model = CrossEncoder(model)

    def rerank(self, query: str, candidates: Sequence[ScoredChunk], top_k: int) -> list[ScoredChunk]:
        if not candidates:
            return []
        pairs = [(query, c.chunk.text) for c in candidates]
        raw = self._model.predict(pairs)
        out: list[ScoredChunk] = []
        for candidate, logit in zip(candidates, raw, strict=True):
            probability = 1.0 / (1.0 + math.exp(-float(logit)))
            out.append(
                ScoredChunk(
                    chunk=candidate.chunk,
                    score=probability,
                    source="rerank",
                    components={**candidate.components, "cross_encoder": probability},
                )
            )
        out.sort(key=lambda sc: -sc.score)
        return out[:top_k]


class NullReranker:
    name = "none"

    def rerank(self, query: str, candidates: Sequence[ScoredChunk], top_k: int) -> list[ScoredChunk]:
        return list(candidates[:top_k])


def get_reranker(settings: Settings | None = None, provider: str | None = None) -> Reranker:
    settings = settings or load_settings()
    if not settings.get("rerank.enabled", True) and provider is None:
        return NullReranker()
    provider = (provider or settings.get("rerank.provider", "auto")).lower()
    model = str(settings.get("rerank.model", "cross-encoder/ms-marco-MiniLM-L-6-v2"))

    order = [provider] if provider != "auto" else ["cross_encoder", "lexical"]
    for candidate in order:
        try:
            if candidate == "cross_encoder":
                if os.environ.get("COPILOT_OFFLINE") == "1":
                    raise RuntimeError("COPILOT_OFFLINE=1 forbids model downloads")
                return CrossEncoderReranker(model)
            if candidate == "lexical":
                return LexicalReranker()
            if candidate in {"none", "null"}:
                return NullReranker()
        except Exception as exc:  # noqa: BLE001 - probe and degrade
            _LOG.info("reranker %s unavailable (%s)", candidate, exc)
    return LexicalReranker()


def describe_reranker(reranker: Reranker) -> dict[str, Any]:
    return {"provider": reranker.name}
