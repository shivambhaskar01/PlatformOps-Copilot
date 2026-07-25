"""Chunking and loader tests."""

from pathlib import Path

from copilot.config import project_root
from copilot.ingest.chunking import chunk_document, markdown_aware_chunks, recursive_chunks
from copilot.ingest.loaders import load_documents, load_file
from copilot.models import Document


def test_markdown_aware_preserves_section_path():
    text = "# Title\n\nintro\n\n## Mitigation\n\n1. rollback\n2. verify\n\n## Verification\n\nok\n"
    pairs = markdown_aware_chunks(text, size=200, overlap=20)
    sections = {s for s, _ in pairs}
    assert any("Mitigation" in s for s in sections)
    assert any("Verification" in s for s in sections)


def test_chunk_document_embeds_heading_in_body():
    doc = Document(
        doc_id="d1",
        source_path="x.md",
        title="Payments OOM",
        text="# Payments OOM\n\n## Mitigation\n\nPrefer rollback over a live limit bump. " * 5,
        doc_type="runbook",
    )
    chunks = chunk_document(doc, strategy="markdown_aware", chunk_size=400, chunk_overlap=40, min_chunk_size=40)
    assert chunks
    assert any("Mitigation" in c.section for c in chunks)
    assert any("Mitigation" in c.text for c in chunks)


def test_recursive_respects_size_budget():
    text = ("paragraph one about OOMKilled.\n\n" * 40) + ("paragraph two about rollback.\n\n" * 40)
    chunks = recursive_chunks(text, size=300, overlap=40)
    assert chunks
    assert all(len(c) <= 340 for c in chunks)  # soft bound; pack can slightly overshoot on long tokens


def test_load_runbook_front_matter():
    path = project_root() / "corpus" / "runbooks" / "payments-api-oom.md"
    docs = load_file(path, project_root())
    assert len(docs) == 1
    doc = docs[0]
    assert doc.doc_type == "runbook"
    assert "payments-api" in doc.services
    assert doc.metadata.get("namespace") == "payments"
    assert "OOMKilled" in doc.text


def test_load_csv_one_doc_per_row():
    path = project_root() / "corpus" / "incidents" / "incident-history.csv"
    docs = load_file(path, project_root())
    assert len(docs) >= 5
    assert any("INC-2041" in d.title or "INC-2041" in d.text for d in docs)


def test_load_documents_corpus_non_empty():
    root = project_root()
    docs = load_documents(
        [root / "corpus" / "runbooks", root / "corpus" / "rcas"],
        [".md"],
        project_root=root,
    )
    assert len(docs) >= 10
