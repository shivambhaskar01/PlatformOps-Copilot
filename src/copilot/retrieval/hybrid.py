"""Hybrid retrieval: BM25 ∪ dense, fused, then reranked.

Why hybrid at all: on an ops corpus the two retrievers fail differently. BM25
nails exact identifiers ("OOMKilled", "payments-api", "504") and misses
paraphrase; dense retrieval handles "pods keep dying" -> "OOMKilled" and misses
rare literals. Reciprocal Rank Fusion combines them using only ranks, so no
score calibration between an unbounded BM25 score and a bounded cosine
similarity is needed:

    RRF(d) = Σ_r 1 / (k + rank_r(d))      k = 60 by convention

Weighted fusion is available for tuning experiments and min-max normalises each
retriever's scores first.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

from copilot.config import Settings, load_settings
from copilot.logging_setup import get_logger
from copilot.models import Chunk, ScoredChunk
from copilot.retrieval.bm25 import BM25Index
from copilot.retrieval.embeddings import Embedder, get_embedder
from copilot.retrieval.rerank import Reranker, get_reranker
from copilot.retrieval.tokenizer import tokenize
from copilot.retrieval.vector_store import VectorStore, get_vector_store

_LOG = get_logger(__name__)

Method = Literal["bm25", "vector", "hybrid", "hybrid_rerank"]


@dataclass(slots=True)
class RetrievalResult:
    query: str
    method: str
    results: list[ScoredChunk] = field(default_factory=list)
    timings_ms: dict[str, int] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def top_score(self) -> float:
        return self.results[0].score if self.results else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "method": self.method,
            "timings_ms": self.timings_ms,
            "meta": self.meta,
            "results": [r.to_dict() for r in self.results],
        }


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[ScoredChunk]],
    k: int = 60,
    labels: Sequence[str] | None = None,
) -> list[ScoredChunk]:
    labels = list(labels or [f"list{i}" for i in range(len(ranked_lists))])
    fused: dict[str, ScoredChunk] = {}
    scores: dict[str, float] = {}
    components: dict[str, dict[str, float]] = {}
    for label, ranked in zip(labels, ranked_lists, strict=False):
        for rank, scored in enumerate(ranked, start=1):
            key = scored.chunk.chunk_id
            contribution = 1.0 / (k + rank)
            scores[key] = scores.get(key, 0.0) + contribution
            bucket = components.setdefault(key, {})
            bucket[f"{label}_rank"] = float(rank)
            bucket[f"{label}_score"] = float(scored.score)
            bucket["rrf"] = scores[key]
            fused.setdefault(key, scored)
    out = [
        ScoredChunk(chunk=fused[key].chunk, score=score, source="hybrid", components=components.get(key, {}))
        for key, score in scores.items()
    ]
    out.sort(key=lambda sc: -sc.score)
    return out


def _min_max(values: Sequence[float]) -> list[float]:
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi - lo < 1e-12:
        return [1.0 for _ in values]
    return [(v - lo) / (hi - lo) for v in values]


def weighted_fusion(
    ranked_lists: Sequence[Sequence[ScoredChunk]],
    weights: Sequence[float],
    labels: Sequence[str] | None = None,
) -> list[ScoredChunk]:
    labels = list(labels or [f"list{i}" for i in range(len(ranked_lists))])
    scores: dict[str, float] = {}
    holder: dict[str, ScoredChunk] = {}
    components: dict[str, dict[str, float]] = {}
    for label, ranked, weight in zip(labels, ranked_lists, weights, strict=False):
        normalised = _min_max([r.score for r in ranked])
        for scored, norm in zip(ranked, normalised, strict=False):
            key = scored.chunk.chunk_id
            scores[key] = scores.get(key, 0.0) + weight * norm
            components.setdefault(key, {})[f"{label}_norm"] = norm
            holder.setdefault(key, scored)
    out = [
        ScoredChunk(chunk=holder[key].chunk, score=score, source="hybrid", components=components.get(key, {}))
        for key, score in scores.items()
    ]
    out.sort(key=lambda sc: -sc.score)
    return out


class HybridRetriever:
    """Owns the BM25 index, the vector store, the embedder and the reranker."""

    def __init__(
        self,
        settings: Settings | None = None,
        bm25: BM25Index | None = None,
        vector_store: VectorStore | None = None,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.bm25 = bm25 if bm25 is not None else self._load_bm25()
        self.embedder = embedder if embedder is not None else get_embedder(self.settings)
        self.vector_store = vector_store if vector_store is not None else get_vector_store(self.settings)
        self.reranker = reranker if reranker is not None else get_reranker(self.settings)

    # ------------------------------------------------------------------ setup
    def _load_bm25(self) -> BM25Index:
        path = self.settings.path("keyword_index.path", ".data/index/bm25.json")
        if not path.is_file():
            _LOG.warning("no BM25 index at %s; run 'copilot ingest' first", path)
            return BM25Index(
                k1=float(self.settings.get("keyword_index.k1", 1.5)),
                b=float(self.settings.get("keyword_index.b", 0.75)),
            )
        return BM25Index.load(path)

    @classmethod
    def from_chunks(cls, chunks: Sequence[Chunk], settings: Settings | None = None, **kwargs: Any) -> HybridRetriever:
        """In-memory retriever. Used by tests and by the eval harness sweeps."""
        settings = settings or load_settings()
        index = BM25Index(
            k1=float(settings.get("keyword_index.k1", 1.5)),
            b=float(settings.get("keyword_index.b", 0.75)),
        ).build(list(chunks))
        embedder = kwargs.pop("embedder", None) or get_embedder(settings)
        from copilot.retrieval.vector_store import NumpyVectorStore

        store = kwargs.pop("vector_store", None)
        if store is None:
            import tempfile

            store = NumpyVectorStore(tempfile.mkdtemp(prefix="copilot-vec-"), "ephemeral")
        if chunks:
            store.add(list(chunks), embedder.embed_documents([c.text for c in chunks]))
        return cls(settings=settings, bm25=index, vector_store=store, embedder=embedder, **kwargs)

    @property
    def ready(self) -> bool:
        return len(self.bm25) > 0 or self.vector_store.count() > 0

    def stats(self) -> dict[str, Any]:
        return {
            "bm25_chunks": len(self.bm25),
            "vector_chunks": self.vector_store.count(),
            "vector_store": self.vector_store.name,
            "embedder": self.embedder.name,
            "embedding_dimension": self.embedder.dimension,
            "reranker": self.reranker.name,
        }

    # -------------------------------------------------------------- retrieval
    def _service_boost(self, query: str, results: Sequence[ScoredChunk]) -> None:
        boost = float(self.settings.get("retrieval.service_match_boost", 0.0) or 0.0)
        if boost <= 0 or not results:
            return
        q_tokens = set(tokenize(query))
        for scored in results:
            services = scored.chunk.metadata.get("services") or []
            if isinstance(services, str):
                services = [s for s in services.split(",") if s]
            hit = any(set(tokenize(str(s))) & q_tokens for s in services)
            if hit:
                scored.score *= 1.0 + boost
                scored.components["service_boost"] = boost
        results_sorted = sorted(results, key=lambda sc: -sc.score)
        for i, scored in enumerate(results_sorted):
            scored.components["boosted_rank"] = float(i + 1)

    def search_bm25(self, query: str, top_k: int | None = None) -> list[ScoredChunk]:
        k = top_k or int(self.settings.get("retrieval.bm25_top_k", 20))
        return self.bm25.search(query, top_k=k)

    def search_vector(self, query: str, top_k: int | None = None) -> list[ScoredChunk]:
        k = top_k or int(self.settings.get("retrieval.vector_top_k", 20))
        if self.vector_store.count() == 0:
            return []
        return self.vector_store.search(self.embedder.embed_query(query), top_k=k)

    def retrieve(
        self,
        query: str,
        method: Method = "hybrid_rerank",
        top_k: int | None = None,
    ) -> RetrievalResult:
        final_k = top_k or int(self.settings.get("retrieval.final_top_k", 6))
        timings: dict[str, int] = {}
        meta: dict[str, Any] = {"method": method, **self.stats()}

        if method == "bm25":
            t0 = time.perf_counter()
            results = self.search_bm25(query, final_k)
            timings["bm25"] = int((time.perf_counter() - t0) * 1000)
        elif method == "vector":
            t0 = time.perf_counter()
            results = self.search_vector(query, final_k)
            timings["vector"] = int((time.perf_counter() - t0) * 1000)
        else:
            t0 = time.perf_counter()
            lexical = self.search_bm25(query)
            timings["bm25"] = int((time.perf_counter() - t0) * 1000)
            t1 = time.perf_counter()
            dense = self.search_vector(query)
            timings["vector"] = int((time.perf_counter() - t1) * 1000)

            t2 = time.perf_counter()
            strategy = str(self.settings.get("retrieval.fusion", "rrf")).lower()
            if strategy == "weighted":
                fused = weighted_fusion(
                    [lexical, dense],
                    [
                        float(self.settings.get("retrieval.weighted.bm25", 0.4)),
                        float(self.settings.get("retrieval.weighted.vector", 0.6)),
                    ],
                    labels=["bm25", "vector"],
                )
            else:
                fused = reciprocal_rank_fusion(
                    [lexical, dense],
                    k=int(self.settings.get("retrieval.rrf_k", 60)),
                    labels=["bm25", "vector"],
                )
            timings["fusion"] = int((time.perf_counter() - t2) * 1000)
            meta["fusion"] = strategy
            meta["candidates"] = {"bm25": len(lexical), "vector": len(dense), "fused": len(fused)}

            self._service_boost(query, fused)
            fused.sort(key=lambda sc: -sc.score)

            if method == "hybrid_rerank":
                candidates = fused[: int(self.settings.get("rerank.candidates", 20))]
                t3 = time.perf_counter()
                results = self.reranker.rerank(query, candidates, final_k)
                timings["rerank"] = int((time.perf_counter() - t3) * 1000)
                meta["reranker"] = self.reranker.name
            else:
                results = fused[:final_k]

        return RetrievalResult(query=query, method=method, results=results, timings_ms=timings, meta=meta)
