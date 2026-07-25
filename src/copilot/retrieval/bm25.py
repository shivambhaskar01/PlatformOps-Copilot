"""Okapi BM25, implemented directly on an inverted index.

score(q, d) = Σ_t IDF(t) · ( f(t,d)·(k1+1) ) / ( f(t,d) + k1·(1 − b + b·|d|/avgdl) )
IDF(t)     = ln( 1 + (N − n(t) + 0.5) / (n(t) + 0.5) )

Why not TF-IDF alone: BM25 saturates term frequency (k1) so a chunk repeating
"timeout" twenty times cannot dominate, and normalises by length (b) so long
runbooks are not penalised into irrelevance. Both matter on an ops corpus where
chunk lengths vary by an order of magnitude.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Sequence

from copilot.logging_setup import get_logger
from copilot.models import Chunk, ScoredChunk
from copilot.retrieval.tokenizer import tokenize

_LOG = get_logger(__name__)

INDEX_VERSION = 2


class BM25Index:
    """Persistent BM25 index over chunks."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.chunks: list[Chunk] = []
        self.doc_freq: dict[str, int] = {}
        self.postings: dict[str, dict[int, int]] = {}
        self.doc_len: list[int] = []
        self.avg_doc_len: float = 0.0

    # ------------------------------------------------------------------ build
    def build(self, chunks: Sequence[Chunk]) -> BM25Index:
        self.chunks = list(chunks)
        self.postings = defaultdict(dict)
        self.doc_len = []
        for idx, chunk in enumerate(self.chunks):
            terms = tokenize(chunk.text)
            counts = Counter(terms)
            self.doc_len.append(len(terms))
            for term, freq in counts.items():
                self.postings[term][idx] = freq
        self.postings = dict(self.postings)
        self.doc_freq = {term: len(posting) for term, posting in self.postings.items()}
        self.avg_doc_len = (sum(self.doc_len) / len(self.doc_len)) if self.doc_len else 0.0
        _LOG.info(
            "bm25 index built: %d chunks, %d unique terms, avgdl=%.1f",
            len(self.chunks),
            len(self.postings),
            self.avg_doc_len,
        )
        return self

    # ----------------------------------------------------------------- search
    def idf(self, term: str) -> float:
        n_docs = len(self.chunks)
        df = self.doc_freq.get(term, 0)
        if df == 0:
            return 0.0
        return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    def score_query(self, query: str) -> dict[int, float]:
        scores: dict[int, float] = defaultdict(float)
        query_terms = Counter(tokenize(query))
        if not query_terms or not self.chunks:
            return {}
        for term, q_freq in query_terms.items():
            posting = self.postings.get(term)
            if not posting:
                continue
            idf = self.idf(term)
            if idf <= 0:
                continue
            # Repeated query terms carry slightly more weight, damped.
            q_weight = 1.0 + math.log(q_freq)
            for doc_idx, freq in posting.items():
                norm = 1.0 - self.b + self.b * (self.doc_len[doc_idx] / (self.avg_doc_len or 1.0))
                scores[doc_idx] += q_weight * idf * (freq * (self.k1 + 1.0)) / (freq + self.k1 * norm)
        return dict(scores)

    def search(self, query: str, top_k: int = 10) -> list[ScoredChunk]:
        scores = self.score_query(query)
        if not scores:
            return []
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]
        return [
            ScoredChunk(chunk=self.chunks[idx], score=float(score), source="bm25", components={"bm25": float(score)})
            for idx, score in ranked
        ]

    def explain(self, query: str, chunk_index: int) -> list[dict[str, Any]]:
        """Per-term contribution for a single chunk. Used by ``copilot explain``."""
        rows: list[dict[str, Any]] = []
        for term in sorted(set(tokenize(query))):
            freq = self.postings.get(term, {}).get(chunk_index, 0)
            if freq == 0:
                rows.append({"term": term, "tf": 0, "df": self.doc_freq.get(term, 0), "idf": 0.0, "contribution": 0.0})
                continue
            idf = self.idf(term)
            norm = 1.0 - self.b + self.b * (self.doc_len[chunk_index] / (self.avg_doc_len or 1.0))
            contribution = idf * (freq * (self.k1 + 1.0)) / (freq + self.k1 * norm)
            rows.append(
                {
                    "term": term,
                    "tf": freq,
                    "df": self.doc_freq.get(term, 0),
                    "idf": round(idf, 4),
                    "contribution": round(contribution, 4),
                }
            )
        return sorted(rows, key=lambda r: -r["contribution"])

    # ------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        return {
            "version": INDEX_VERSION,
            "k1": self.k1,
            "b": self.b,
            "avg_doc_len": self.avg_doc_len,
            "doc_len": self.doc_len,
            "chunks": [c.to_dict() for c in self.chunks],
            "postings": {term: {str(k): v for k, v in posting.items()} for term, posting in self.postings.items()},
        }

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh)
        tmp.replace(path)
        _LOG.info("bm25 index written to %s (%.1f KiB)", path, path.stat().st_size / 1024)
        return path

    @classmethod
    def load(cls, path: str | Path) -> BM25Index:
        path = Path(path)
        with path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if payload.get("version") != INDEX_VERSION:
            raise ValueError(
                f"bm25 index at {path} has version {payload.get('version')}, expected {INDEX_VERSION}; re-run 'copilot ingest'"
            )
        index = cls(k1=float(payload.get("k1", 1.5)), b=float(payload.get("b", 0.75)))
        index.chunks = [Chunk.from_dict(c) for c in payload.get("chunks", [])]
        index.doc_len = [int(x) for x in payload.get("doc_len", [])]
        index.avg_doc_len = float(payload.get("avg_doc_len", 0.0))
        index.postings = {
            term: {int(k): int(v) for k, v in posting.items()}
            for term, posting in (payload.get("postings") or {}).items()
        }
        index.doc_freq = {term: len(posting) for term, posting in index.postings.items()}
        return index

    @classmethod
    def load_or_build(cls, path: str | Path, chunks: Iterable[Chunk] | None = None, **kwargs: float) -> BM25Index:
        path = Path(path)
        if path.is_file():
            try:
                return cls.load(path)
            except (ValueError, json.JSONDecodeError) as exc:
                _LOG.warning("rebuilding bm25 index: %s", exc)
        if chunks is None:
            raise FileNotFoundError(f"no bm25 index at {path} and no chunks supplied; run 'copilot ingest'")
        return cls(**kwargs).build(list(chunks))  # type: ignore[arg-type]

    def __len__(self) -> int:
        return len(self.chunks)
