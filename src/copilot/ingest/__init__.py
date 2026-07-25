"""Document ingestion: loading, chunking, index building."""

from copilot.ingest.chunking import chunk_document, get_chunker
from copilot.ingest.loaders import load_documents, load_file
from copilot.ingest.pipeline import IngestReport, ingest

__all__ = [
    "IngestReport",
    "chunk_document",
    "get_chunker",
    "ingest",
    "load_documents",
    "load_file",
]
