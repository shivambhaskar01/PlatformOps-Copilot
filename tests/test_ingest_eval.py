"""End-to-end-ish: ingest the real corpus and score a few golden questions."""

from copilot.eval.harness import run_eval
from copilot.ingest.pipeline import ingest


def test_ingest_and_eval_smoke(settings, tmp_path):
    report = ingest(settings=settings, reset=True)
    assert report.chunks >= 30
    assert report.documents >= 15

    eval_report = run_eval(
        settings=settings,
        methods=["bm25", "hybrid_rerank"],
    )
    assert eval_report.n_questions >= 10
    hybrid = eval_report.by_method["hybrid_rerank"]
    # Hashing embeddings are weak; require only that lexical hybrid clears a modest bar.
    # BM25 alone on this corpus should clear a high bar.
    bm25 = eval_report.by_method["bm25"]
    assert bm25.metrics["hit@5"] >= 0.7, bm25.metrics
    assert hybrid.metrics["hit@5"] >= 0.6, hybrid.metrics
