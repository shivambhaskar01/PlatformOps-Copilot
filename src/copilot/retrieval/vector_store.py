"""Vector stores behind one narrow interface.

``chroma`` is the primary backend (persistent HNSW, metadata filtering). The
bundled ``numpy`` store is a flat exact-search fallback: at a few thousand
chunks a brute-force cosine scan is sub-millisecond, so an ops knowledge base
does not need an ANN index to be useful, and CI gets a zero-dependency path.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol, Sequence

import numpy as np

from copilot.config import Settings, load_settings
from copilot.logging_setup import get_logger
from copilot.models import Chunk, ScoredChunk

_LOG = get_logger(__name__)

_LIST_META_KEYS = ("services", "tags", "owners")


class VectorStore(Protocol):
    name: str

    def reset(self) -> None: ...

    def add(self, chunks: Sequence[Chunk], vectors: np.ndarray) -> None: ...

    def search(self, vector: np.ndarray, top_k: int = 10) -> list[ScoredChunk]: ...

    def count(self) -> int: ...

    def persist(self) -> None: ...


def _flatten_metadata(chunk: Chunk) -> dict[str, Any]:
    """Chroma only accepts scalar metadata values."""
    meta: dict[str, Any] = {
        "doc_id": chunk.doc_id,
        "source_path": chunk.source_path,
        "title": chunk.title,
        "section": chunk.section,
        "ordinal": chunk.ordinal,
        "doc_type": chunk.doc_type,
    }
    for key, value in (chunk.metadata or {}).items():
        if isinstance(value, (str, int, float, bool)):
            meta[key] = value
        elif isinstance(value, (list, tuple)) and key in _LIST_META_KEYS:
            meta[key] = ",".join(str(v) for v in value)
    return meta


def _rebuild_chunk(chunk_id: str, text: str, meta: dict[str, Any]) -> Chunk:
    reserved = {"doc_id", "source_path", "title", "section", "ordinal", "doc_type"}
    extra = {k: v for k, v in meta.items() if k not in reserved}
    for key in _LIST_META_KEYS:
        if isinstance(extra.get(key), str):
            extra[key] = [v for v in extra[key].split(",") if v]
    return Chunk(
        chunk_id=chunk_id,
        doc_id=str(meta.get("doc_id", "")),
        source_path=str(meta.get("source_path", "")),
        title=str(meta.get("title", "")),
        text=text,
        ordinal=int(meta.get("ordinal", 0) or 0),
        section=str(meta.get("section", "") or ""),
        doc_type=str(meta.get("doc_type", "reference")),
        metadata=extra,
    )


class NumpyVectorStore:
    """Flat cosine store persisted as ``vectors.npy`` + ``chunks.json``."""

    name = "numpy"

    def __init__(self, path: str | Path, collection: str = "platform_ops_kb") -> None:
        self.dir = Path(path) / collection
        self.dir.mkdir(parents=True, exist_ok=True)
        self.vectors_path = self.dir / "vectors.npy"
        self.meta_path = self.dir / "chunks.json"
        self._vectors: np.ndarray | None = None
        self._chunks: list[Chunk] = []
        self._load()

    def _load(self) -> None:
        if self.vectors_path.is_file() and self.meta_path.is_file():
            try:
                self._vectors = np.load(self.vectors_path)
                with self.meta_path.open("r", encoding="utf-8") as fh:
                    self._chunks = [Chunk.from_dict(c) for c in json.load(fh)]
                if self._vectors is not None and len(self._chunks) != len(self._vectors):
                    _LOG.warning("vector/chunk count mismatch; resetting numpy store")
                    self.reset()
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                _LOG.warning("could not load numpy vector store (%s); starting empty", exc)
                self.reset()

    def reset(self) -> None:
        self._vectors = None
        self._chunks = []
        for path in (self.vectors_path, self.meta_path):
            path.unlink(missing_ok=True)

    def add(self, chunks: Sequence[Chunk], vectors: np.ndarray) -> None:
        if len(chunks) == 0:
            return
        vectors = np.asarray(vectors, dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[0] != len(chunks):
            raise ValueError(f"expected {len(chunks)} vectors, got shape {vectors.shape}")
        self._vectors = vectors if self._vectors is None else np.vstack([self._vectors, vectors])
        self._chunks.extend(chunks)

    def search(self, vector: np.ndarray, top_k: int = 10) -> list[ScoredChunk]:
        if self._vectors is None or not len(self._chunks):
            return []
        query = np.asarray(vector, dtype=np.float32).reshape(-1)
        norm = np.linalg.norm(query) or 1.0
        sims = (self._vectors @ (query / norm)).astype(float)
        k = min(top_k, len(sims))
        top = np.argpartition(-sims, k - 1)[:k]
        top = top[np.argsort(-sims[top])]
        return [
            ScoredChunk(
                chunk=self._chunks[int(i)],
                score=float(sims[int(i)]),
                source="vector",
                components={"cosine": float(sims[int(i)])},
            )
            for i in top
        ]

    def count(self) -> int:
        return len(self._chunks)

    def persist(self) -> None:
        if self._vectors is None:
            return
        np.save(self.vectors_path, self._vectors)
        with self.meta_path.open("w", encoding="utf-8") as fh:
            json.dump([c.to_dict() for c in self._chunks], fh)
        _LOG.info("numpy vector store persisted: %d vectors -> %s", self.count(), self.dir)


class ChromaVectorStore:
    name = "chroma"

    def __init__(self, path: str | Path, collection: str, distance: str = "cosine") -> None:
        import chromadb  # type: ignore import-not-found
        from chromadb.config import Settings as ChromaSettings  # type: ignore import-not-found

        Path(path).mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(
            path=str(path), settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True)
        )
        self._collection_name = collection
        self._distance = distance
        self._collection = self._client.get_or_create_collection(
            name=collection, metadata={"hnsw:space": distance}
        )

    def reset(self) -> None:
        try:
            self._client.delete_collection(self._collection_name)
        except Exception as exc:  # noqa: BLE001 - collection may not exist yet
            _LOG.debug("chroma delete_collection: %s", exc)
        self._collection = self._client.get_or_create_collection(
            name=self._collection_name, metadata={"hnsw:space": self._distance}
        )

    def add(self, chunks: Sequence[Chunk], vectors: np.ndarray) -> None:
        if not len(chunks):
            return
        self._collection.add(
            ids=[c.chunk_id for c in chunks],
            embeddings=[v.tolist() for v in np.asarray(vectors, dtype=np.float32)],
            documents=[c.text for c in chunks],
            metadatas=[_flatten_metadata(c) for c in chunks],
        )

    def search(self, vector: np.ndarray, top_k: int = 10) -> list[ScoredChunk]:
        if self.count() == 0:
            return []
        result = self._collection.query(
            query_embeddings=[np.asarray(vector, dtype=np.float32).reshape(-1).tolist()],
            n_results=min(top_k, self.count()),
            include=["documents", "metadatas", "distances"],
        )
        ids = (result.get("ids") or [[]])[0]
        docs = (result.get("documents") or [[]])[0]
        metas = (result.get("metadatas") or [[]])[0]
        dists = (result.get("distances") or [[]])[0]
        out: list[ScoredChunk] = []
        for chunk_id, text, meta, distance in zip(ids, docs, metas, dists, strict=False):
            similarity = 1.0 - float(distance) if self._distance == "cosine" else -float(distance)
            out.append(
                ScoredChunk(
                    chunk=_rebuild_chunk(chunk_id, text or "", dict(meta or {})),
                    score=similarity,
                    source="vector",
                    components={"cosine": similarity},
                )
            )
        return out

    def count(self) -> int:
        return int(self._collection.count())

    def persist(self) -> None:
        # PersistentClient writes through on every mutation.
        return None


def get_vector_store(settings: Settings | None = None, provider: str | None = None) -> VectorStore:
    settings = settings or load_settings()
    provider = (provider or settings.get("vector_store.provider", "auto")).lower()
    path = settings.path("vector_store.path", ".data/vectors")
    collection = str(settings.get("vector_store.collection", "platform_ops_kb"))
    distance = str(settings.get("vector_store.distance", "cosine"))

    order = [provider] if provider != "auto" else ["chroma", "numpy"]
    for candidate in order:
        try:
            if candidate == "chroma":
                store: VectorStore = ChromaVectorStore(path / "chroma", collection, distance)
                _LOG.info("vector store: chroma at %s", path / "chroma")
                return store
            if candidate == "numpy":
                _LOG.info("vector store: numpy (flat exact search) at %s", path)
                return NumpyVectorStore(path, collection)
        except Exception as exc:  # noqa: BLE001 - fall through to the next backend
            _LOG.info("vector store %s unavailable (%s)", candidate, exc)
    _LOG.warning("falling back to the numpy vector store")
    return NumpyVectorStore(path, collection)
