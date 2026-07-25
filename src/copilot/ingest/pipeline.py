"""Ingestion pipeline: load -> chunk -> BM25 index + vector store.

Indexing is a full rebuild by default. Incremental upserts are tempting but a
knowledge base whose chunk ids change with every edit is a debugging trap; a
corpus of this size rebuilds in seconds, so correctness wins.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from copilot.config import Settings, load_settings
from copilot.ingest.chunking import chunk_document
from copilot.ingest.loaders import load_documents
from copilot.logging_setup import get_logger
from copilot.models import Chunk, Document
from copilot.retrieval.bm25 import BM25Index
from copilot.retrieval.embeddings import get_embedder
from copilot.retrieval.vector_store import get_vector_store

_LOG = get_logger(__name__)


@dataclass
class IngestReport:
    documents: int = 0
    chunks: int = 0
    by_doc_type: dict[str, int] = field(default_factory=dict)
    skipped_files: int = 0
    bm25_path: str = ""
    vector_store: str = ""
    embedder: str = ""
    embedding_dimension: int = 0
    duration_ms: int = 0
    chunk_chars: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "documents": self.documents,
            "chunks": self.chunks,
            "by_doc_type": self.by_doc_type,
            "skipped_files": self.skipped_files,
            "bm25_path": self.bm25_path,
            "vector_store": self.vector_store,
            "embedder": self.embedder,
            "embedding_dimension": self.embedding_dimension,
            "duration_ms": self.duration_ms,
            "chunk_chars": self.chunk_chars,
        }

    def render(self) -> str:
        lines = [
            f"documents        : {self.documents}",
            f"chunks           : {self.chunks}",
            f"by doc type      : {', '.join(f'{k}={v}' for k, v in sorted(self.by_doc_type.items())) or '-'}",
            f"chunk chars      : min={self.chunk_chars.get('min', 0):.0f} "
            f"avg={self.chunk_chars.get('avg', 0):.0f} max={self.chunk_chars.get('max', 0):.0f}",
            f"bm25 index       : {self.bm25_path}",
            f"vector store     : {self.vector_store}",
            f"embeddings       : {self.embedder} (dim {self.embedding_dimension})",
            f"elapsed          : {self.duration_ms} ms",
        ]
        return "\n".join(lines)


def build_chunks(documents: list[Document], settings: Settings) -> list[Chunk]:
    strategy = str(settings.get("chunking.strategy", "markdown_aware"))
    chunks: list[Chunk] = []
    for document in documents:
        chunks.extend(
            chunk_document(
                document,
                strategy=strategy,
                chunk_size=int(settings.get("chunking.chunk_size", 900)),
                chunk_overlap=int(settings.get("chunking.chunk_overlap", 150)),
                min_chunk_size=int(settings.get("chunking.min_chunk_size", 120)),
                heading_levels=settings.get("chunking.heading_levels", [1, 2, 3]),
            )
        )
    # Identical text in two documents produces identical chunk ids; keep the
    # first so the vector store never sees duplicate ids.
    seen: set[str] = set()
    unique: list[Chunk] = []
    for chunk in chunks:
        if chunk.chunk_id in seen:
            continue
        seen.add(chunk.chunk_id)
        unique.append(chunk)
    if len(unique) != len(chunks):
        _LOG.info("dropped %d duplicate chunks", len(chunks) - len(unique))
    return unique


def ingest(settings: Settings | None = None, reset: bool = True, roots: list[Path] | None = None) -> IngestReport:
    settings = settings or load_settings()
    started = time.perf_counter()

    corpus_roots = roots if roots is not None else settings.corpus_roots
    documents = load_documents(
        corpus_roots,
        settings.get("corpus.include_extensions", [".md", ".txt"]),
        settings.get("corpus.exclude_globs", []),
        project_root=settings.root,
    )
    if not documents:
        raise RuntimeError(
            f"no documents found under {[str(r) for r in corpus_roots]}; check corpus.roots in config/settings.yaml"
        )

    chunks = build_chunks(documents, settings)
    if not chunks:
        raise RuntimeError("documents loaded but no chunks produced; check chunking settings")

    bm25_path = settings.path("keyword_index.path", ".data/index/bm25.json")
    index = BM25Index(
        k1=float(settings.get("keyword_index.k1", 1.5)),
        b=float(settings.get("keyword_index.b", 0.75)),
    ).build(chunks)
    index.save(bm25_path)

    embedder = get_embedder(settings)
    store = get_vector_store(settings)
    if reset:
        store.reset()
    batch_size = int(settings.get("embeddings.batch_size", 32))
    for start in range(0, len(chunks), batch_size):
        batch = chunks[start : start + batch_size]
        store.add(batch, embedder.embed_documents([c.text for c in batch]))
        _LOG.debug("embedded %d/%d chunks", min(start + batch_size, len(chunks)), len(chunks))
    store.persist()

    by_type: dict[str, int] = {}
    for chunk in chunks:
        by_type[chunk.doc_type] = by_type.get(chunk.doc_type, 0) + 1
    lengths = [len(c.text) for c in chunks]

    report = IngestReport(
        documents=len(documents),
        chunks=len(chunks),
        by_doc_type=by_type,
        bm25_path=str(bm25_path),
        vector_store=store.name,
        embedder=embedder.name,
        embedding_dimension=embedder.dimension,
        duration_ms=int((time.perf_counter() - started) * 1000),
        chunk_chars={
            "min": float(min(lengths)),
            "avg": float(sum(lengths) / len(lengths)),
            "max": float(max(lengths)),
        },
    )
    _LOG.info("ingest complete: %d docs -> %d chunks in %d ms", report.documents, report.chunks, report.duration_ms)
    return report
