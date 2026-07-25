"""Embedding providers with deterministic degradation.

Preference order when ``embeddings.provider: auto``:

1. ``sentence_transformers`` - best quality, needs the model downloaded once.
2. ``ollama``               - reuses the local inference server (nomic-embed-text).
3. ``hashing``              - dependency-free fallback so the dense path always
   works in CI and offline. It is a signed hashing-trick projection of the
   analyzed tokens: cheap, deterministic, and lexical rather than semantic. Good
   enough to exercise the pipeline, not good enough for production recall - the
   eval harness prints which provider produced a report for exactly this reason.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol, Sequence

import numpy as np

from copilot.config import Settings, load_settings
from copilot.logging_setup import get_logger
from copilot.retrieval.tokenizer import tokenize

_LOG = get_logger(__name__)


class Embedder(Protocol):
    name: str
    dimension: int

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def _l2_normalise(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return matrix / norms


class HashingEmbedder:
    """Signed hashing-trick embedder with sublinear TF and IDF-free weighting."""

    name = "hashing"

    def __init__(self, dimension: int = 384, ngram_chars: int = 4) -> None:
        self.dimension = dimension
        self.ngram_chars = ngram_chars

    def _bucket(self, token: str) -> tuple[int, float]:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % self.dimension
        sign = 1.0 if (value >> 63) & 1 else -1.0
        return index, sign

    def _vector(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dimension, dtype=np.float32)
        tokens = tokenize(text)
        if not tokens:
            return vec
        counts: dict[str, int] = {}
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
        for token, tf in counts.items():
            weight = 1.0 + math.log(tf)
            index, sign = self._bucket(token)
            vec[index] += sign * weight
            # Character n-grams add robustness to typos and shared roots
            # ("throttling"/"throttled") that whole-token hashing misses.
            for i in range(0, max(len(token) - self.ngram_chars + 1, 0)):
                gram = token[i : i + self.ngram_chars]
                g_index, g_sign = self._bucket(f"#{gram}")
                vec[g_index] += 0.35 * g_sign * weight
        return vec

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        return _l2_normalise(np.vstack([self._vector(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return _l2_normalise(self._vector(text).reshape(1, -1))[0]


class SentenceTransformerEmbedder:
    name = "sentence_transformers"

    def __init__(self, model: str, batch_size: int = 32) -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore import-not-found

        self.model_name = model
        self._model = SentenceTransformer(model)
        self.dimension = int(self._model.get_sentence_embedding_dimension())
        self.batch_size = batch_size

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        vectors = self._model.encode(
            list(texts),
            batch_size=self.batch_size,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return np.asarray(vectors, dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        vector = self._model.encode(
            [text], convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False
        )
        return np.asarray(vector, dtype=np.float32)[0]


class OllamaEmbedder:
    name = "ollama"

    def __init__(self, base_url: str, model: str, timeout: int = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.dimension = len(self._embed_one("dimension probe"))

    def _embed_one(self, text: str) -> list[float]:
        payload = json.dumps({"model": self.model, "prompt": text}).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/embeddings",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
            body = json.loads(response.read().decode("utf-8"))
        vector = body.get("embedding") or []
        if not vector:
            raise RuntimeError(f"ollama returned no embedding for model {self.model}")
        return [float(v) for v in vector]

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        rows = [self._embed_one(t) for t in texts]
        return _l2_normalise(np.asarray(rows, dtype=np.float32))

    def embed_query(self, text: str) -> np.ndarray:
        return _l2_normalise(np.asarray([self._embed_one(text)], dtype=np.float32))[0]


class CachedEmbedder:
    """Disk cache keyed by sha256(provider|model|text).

    Re-ingesting a corpus where two documents changed should not re-embed the
    other few hundred chunks.
    """

    def __init__(self, inner: Embedder, cache_path: Path) -> None:
        self.inner = inner
        self.name = f"{inner.name}+cache"
        self.dimension = inner.dimension
        self.cache_path = cache_path
        self._cache: dict[str, list[float]] = {}
        self._dirty = False
        self._load()

    def _key(self, text: str) -> str:
        raw = f"{self.inner.name}|{getattr(self.inner, 'model_name', getattr(self.inner, 'model', ''))}|{text}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _load(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            with self.cache_path.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if loaded.get("dimension") == self.dimension:
                self._cache = loaded.get("vectors", {})
        except (json.JSONDecodeError, OSError) as exc:
            _LOG.warning("ignoring unreadable embedding cache: %s", exc)

    def flush(self) -> None:
        if not self._dirty:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        with self.cache_path.open("w", encoding="utf-8") as fh:
            json.dump({"dimension": self.dimension, "vectors": self._cache}, fh)
        self._dirty = False

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        missing = [t for t in texts if self._key(t) not in self._cache]
        if missing:
            fresh = self.inner.embed_documents(missing)
            for text, vector in zip(missing, fresh, strict=True):
                self._cache[self._key(text)] = [float(v) for v in vector]
                self._dirty = True
            self.flush()
        return np.asarray([self._cache[self._key(t)] for t in texts], dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self.inner.embed_query(text)


def _ollama_available(base_url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/api/tags", timeout=timeout):  # noqa: S310
            return True
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def get_embedder(settings: Settings | None = None, provider: str | None = None) -> Embedder:
    settings = settings or load_settings()
    provider = (provider or settings.get("embeddings.provider", "auto")).lower()
    model = str(settings.get("embeddings.model", "sentence-transformers/all-MiniLM-L6-v2"))
    ollama_model = str(settings.get("embeddings.ollama_model", "nomic-embed-text"))
    base_url = str(settings.get("llm.base_url", "http://localhost:11434"))
    dimension = int(settings.get("embeddings.dimension", 384))
    batch_size = int(settings.get("embeddings.batch_size", 32))
    cache_path = settings.path("vector_store.path", ".data/vectors") / "embedding_cache.json"

    order = [provider] if provider != "auto" else ["sentence_transformers", "ollama", "hashing"]
    errors: list[str] = []
    for candidate in order:
        try:
            if candidate == "sentence_transformers":
                if os.environ.get("COPILOT_OFFLINE") == "1":
                    raise RuntimeError("COPILOT_OFFLINE=1 forbids model downloads")
                embedder: Embedder = SentenceTransformerEmbedder(model, batch_size=batch_size)
                return CachedEmbedder(embedder, cache_path)
            if candidate == "ollama":
                if not _ollama_available(base_url):
                    raise RuntimeError(f"ollama not reachable at {base_url}")
                return CachedEmbedder(OllamaEmbedder(base_url, ollama_model), cache_path)
            if candidate == "hashing":
                return HashingEmbedder(dimension=dimension)
            errors.append(f"unknown provider {candidate!r}")
        except Exception as exc:  # noqa: BLE001 - provider probing is best-effort by design
            errors.append(f"{candidate}: {exc}")
            _LOG.info("embedding provider %s unavailable (%s)", candidate, exc)
    _LOG.warning("no configured embedding provider worked (%s); using hashing", "; ".join(errors))
    return HashingEmbedder(dimension=dimension)


def describe_embedder(embedder: Embedder) -> dict[str, Any]:
    return {"provider": embedder.name, "dimension": embedder.dimension}
