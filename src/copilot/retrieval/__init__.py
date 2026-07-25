"""Retrieval: lexical (BM25/TF-IDF), dense (embeddings + vector store), hybrid fusion, reranking."""

from copilot.retrieval.bm25 import BM25Index
from copilot.retrieval.embeddings import get_embedder
from copilot.retrieval.hybrid import HybridRetriever
from copilot.retrieval.rerank import get_reranker
from copilot.retrieval.tfidf import TfIdfIndex
from copilot.retrieval.vector_store import get_vector_store

__all__ = [
    "BM25Index",
    "HybridRetriever",
    "TfIdfIndex",
    "get_embedder",
    "get_reranker",
    "get_vector_store",
]
