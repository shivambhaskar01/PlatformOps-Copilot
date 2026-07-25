"""TF-IDF with cosine similarity.

Kept alongside BM25 for the side-by-side comparison in ``copilot compare``: it
makes the failure mode of pure lexical scoring visible (no term-frequency
saturation, no length normalisation beyond the L2 norm) before dense retrieval
is introduced.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Sequence

from copilot.models import Chunk, ScoredChunk
from copilot.retrieval.tokenizer import tokenize


class TfIdfIndex:
    def __init__(self, sublinear_tf: bool = True) -> None:
        self.sublinear_tf = sublinear_tf
        self.chunks: list[Chunk] = []
        self.vectors: list[dict[str, float]] = []
        self.idf: dict[str, float] = {}

    def build(self, chunks: Sequence[Chunk]) -> TfIdfIndex:
        self.chunks = list(chunks)
        term_docs: dict[str, int] = defaultdict(int)
        raw_counts: list[Counter[str]] = []
        for chunk in self.chunks:
            counts = Counter(tokenize(chunk.text))
            raw_counts.append(counts)
            for term in counts:
                term_docs[term] += 1

        n = len(self.chunks) or 1
        # Smoothed IDF keeps weights finite for terms present in every chunk.
        self.idf = {term: math.log((1 + n) / (1 + df)) + 1.0 for term, df in term_docs.items()}

        self.vectors = []
        for counts in raw_counts:
            vec: dict[str, float] = {}
            for term, tf in counts.items():
                weight = (1.0 + math.log(tf)) if self.sublinear_tf else float(tf)
                vec[term] = weight * self.idf.get(term, 0.0)
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self.vectors.append({t: v / norm for t, v in vec.items()})
        return self

    def _query_vector(self, query: str) -> dict[str, float]:
        counts = Counter(tokenize(query))
        vec: dict[str, float] = {}
        for term, tf in counts.items():
            if term not in self.idf:
                continue
            weight = (1.0 + math.log(tf)) if self.sublinear_tf else float(tf)
            vec[term] = weight * self.idf[term]
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    def search(self, query: str, top_k: int = 10) -> list[ScoredChunk]:
        q = self._query_vector(query)
        if not q or not self.chunks:
            return []
        scored: list[tuple[int, float]] = []
        for idx, vec in enumerate(self.vectors):
            # Iterate the shorter vector: query vectors are tiny.
            score = sum(weight * vec.get(term, 0.0) for term, weight in q.items())
            if score > 0:
                scored.append((idx, score))
        scored.sort(key=lambda kv: (-kv[1], kv[0]))
        return [
            ScoredChunk(chunk=self.chunks[i], score=float(s), source="tfidf", components={"tfidf": float(s)})
            for i, s in scored[:top_k]
        ]

    def __len__(self) -> int:
        return len(self.chunks)
