"""BM25, TF-IDF, fusion and hybrid retrieval tests."""

from copilot.retrieval.bm25 import BM25Index
from copilot.retrieval.hybrid import reciprocal_rank_fusion
from copilot.retrieval.tfidf import TfIdfIndex
from copilot.retrieval.tokenizer import tokenize
from copilot.models import Chunk, ScoredChunk


def test_tokenizer_splits_crashloopbackoff():
    tokens = set(tokenize("CrashLoopBackOff OOMKilled payments-api"))
    assert "crashloopbackoff" in tokens or "crashloop" in tokens
    assert "oomkilled" in tokens or "oom" in tokens
    # Light stemming turns "payments" into "payment"; both are acceptable.
    assert "payment" in tokens or "payments" in tokens
    assert "api" in tokens


def test_bm25_ranks_exact_identifier_first(sample_chunks):
    index = BM25Index().build(sample_chunks)
    hits = index.search("OOMKilled CrashLoopBackOff payments-api", top_k=3)
    assert hits
    assert "payments-api-oom" in hits[0].chunk.source_path or hits[0].chunk.doc_id.startswith("rb-oom")


def test_bm25_persistence_roundtrip(sample_chunks, tmp_path):
    path = tmp_path / "bm25.json"
    index = BM25Index(k1=1.2, b=0.8).build(sample_chunks)
    index.save(path)
    loaded = BM25Index.load(path)
    assert len(loaded) == len(index)
    assert loaded.k1 == 1.2
    a = index.search("OOMKilled", top_k=3)
    b = loaded.search("OOMKilled", top_k=3)
    assert [h.chunk.chunk_id for h in a] == [h.chunk.chunk_id for h in b]


def test_tfidf_finds_ingress(sample_chunks):
    index = TfIdfIndex().build(sample_chunks)
    hits = index.search("ingress 502 empty Endpoints", top_k=3)
    assert hits
    assert "ingress" in hits[0].chunk.source_path or hits[0].chunk.doc_id.startswith("rb-ingress")


def test_rrf_prefers_agreement():
    def sc(doc_id: str, score: float) -> ScoredChunk:
        return ScoredChunk(
            chunk=Chunk(chunk_id=doc_id, doc_id=doc_id, source_path=doc_id, title=doc_id, text=doc_id),
            score=score,
            source="test",
        )

    list_a = [sc("shared", 10), sc("only-a", 9)]
    list_b = [sc("only-b", 10), sc("shared", 8)]
    fused = reciprocal_rank_fusion([list_a, list_b], k=60, labels=["a", "b"])
    assert fused[0].chunk.chunk_id == "shared"


def test_hybrid_retriever_methods(retriever):
    for method in ("bm25", "vector", "hybrid", "hybrid_rerank"):
        result = retriever.retrieve("payments-api OOMKilled", method=method, top_k=3)
        assert result.results, f"{method} returned nothing"
        assert result.method == method


def test_reranker_prefers_runbook_for_how_to(retriever):
    result = retriever.retrieve(
        "how do I fix payments-api CrashLoopBackOff OOMKilled",
        method="hybrid_rerank",
        top_k=3,
    )
    assert result.results
    # Remediation intent should surface the runbook ahead of the RCA.
    assert result.results[0].chunk.doc_type == "runbook"
