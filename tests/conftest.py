"""Shared fixtures. Every test that touches the index gets an isolated data dir."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from copilot.config import Settings, load_policy, load_settings, project_root, reset_config_cache
from copilot.ingest.chunking import chunk_document
from copilot.ingest.loaders import load_documents
from copilot.models import Document
from copilot.retrieval.bm25 import BM25Index
from copilot.retrieval.embeddings import HashingEmbedder
from copilot.retrieval.hybrid import HybridRetriever
from copilot.retrieval.vector_store import NumpyVectorStore


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("COPILOT_HOME", str(project_root()))
    monkeypatch.setenv("COPILOT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("COPILOT_SIMULATE", "1")
    monkeypatch.setenv("COPILOT_MODE", "read_only")
    monkeypatch.setenv("COPILOT_OFFLINE", "1")
    monkeypatch.delenv("COPILOT_APPROVAL_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    reset_config_cache()
    yield tmp_path
    reset_config_cache()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    reset_config_cache()
    s = load_settings()
    # Point mutable paths at the temp dir regardless of what YAML says.
    s.data.setdefault("vector_store", {})["path"] = str(tmp_path / "vectors")
    s.data.setdefault("keyword_index", {})["path"] = str(tmp_path / "bm25.json")
    s.data.setdefault("audit", {})["path"] = str(tmp_path / "audit.jsonl")
    s.data.setdefault("embeddings", {})["provider"] = "hashing"
    s.data.setdefault("vector_store", {})["provider"] = "numpy"
    s.data.setdefault("rerank", {})["provider"] = "lexical"
    s.data.setdefault("llm", {})["provider"] = "extractive"
    return s


@pytest.fixture
def policy() -> dict:
    return load_policy()


@pytest.fixture
def sample_docs() -> list[Document]:
    return [
        Document(
            doc_id="rb-oom",
            source_path="corpus/runbooks/payments-api-oom.md",
            title="Payments API CrashLoop / OOMKilled",
            text=(
                "# Payments API CrashLoop / OOMKilled\n\n"
                "## Symptoms\n\n"
                "payments-api pods flip between Running and CrashLoopBackOff. "
                "Last State Terminated Reason OOMKilled Exit Code 137.\n\n"
                "## Mitigation\n\n"
                "1. Prefer rollback over a live limit bump.\n"
                "2. Do not restart the deployment as a first action.\n"
                "3. Trigger rollback.yml with the previous healthy revision.\n"
            ),
            doc_type="runbook",
            metadata={"services": ["payments-api"], "namespace": "payments"},
        ),
        Document(
            doc_id="rca-oom",
            source_path="corpus/rcas/2024-11-payments-api-oom.md",
            title="INC-2041 Payments API OOM",
            text=(
                "# INC-2041\n\n"
                "## Root cause\n\n"
                "Build 2024.11.3 removed the soft bound on the settlement cache "
                "and the memory limit was lowered to 768Mi in the same release train.\n\n"
                "## Detection gaps\n\n"
                "No alert on working-set approaching 90% of the limit.\n"
            ),
            doc_type="rca",
            metadata={"services": ["payments-api"], "namespace": "payments", "incident_id": "INC-2041"},
        ),
        Document(
            doc_id="rb-ingress",
            source_path="corpus/runbooks/ingress-5xx.md",
            title="Ingress 5xx Spike",
            text=(
                "# Ingress 5xx Spike\n\n"
                "## Symptoms\n\n"
                "nginx ingress returning 502 when Endpoints are empty after a selector drift.\n\n"
                "## Mitigation\n\n"
                "Restore the Service selector; do not restart the ingress controller.\n"
            ),
            doc_type="runbook",
            metadata={"services": ["ingress-nginx"], "namespace": "platform"},
        ),
    ]


@pytest.fixture
def sample_chunks(sample_docs: list[Document]):
    chunks = []
    for doc in sample_docs:
        chunks.extend(chunk_document(doc, strategy="markdown_aware", chunk_size=500, chunk_overlap=50))
    return chunks


@pytest.fixture
def retriever(settings: Settings, sample_chunks) -> HybridRetriever:
    store = NumpyVectorStore(Path(settings.get("vector_store.path")), "test")
    embedder = HashingEmbedder(dimension=64)
    store.add(sample_chunks, embedder.embed_documents([c.text for c in sample_chunks]))
    index = BM25Index(k1=1.5, b=0.75).build(sample_chunks)
    from copilot.retrieval.rerank import LexicalReranker

    return HybridRetriever(
        settings=settings,
        bm25=index,
        vector_store=store,
        embedder=embedder,
        reranker=LexicalReranker(),
    )


@pytest.fixture
def corpus_retriever(settings: Settings) -> HybridRetriever:
    """Build a retriever over the real corpus — used by integration-ish tests."""
    docs = load_documents(settings.corpus_roots, [".md", ".txt", ".csv"], project_root=settings.root)
    assert docs, "corpus is empty — check COPILOT_HOME"
    chunks = []
    for doc in docs:
        chunks.extend(chunk_document(doc, strategy="markdown_aware", chunk_size=900, chunk_overlap=150))
    embedder = HashingEmbedder(dimension=128)
    store = NumpyVectorStore(Path(settings.get("vector_store.path")), "corpus")
    store.add(chunks, embedder.embed_documents([c.text for c in chunks]))
    index = BM25Index().build(chunks)
    from copilot.retrieval.rerank import LexicalReranker

    return HybridRetriever(
        settings=settings,
        bm25=index,
        vector_store=store,
        embedder=embedder,
        reranker=LexicalReranker(),
    )
