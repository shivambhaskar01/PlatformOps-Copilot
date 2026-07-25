"""Core data structures shared by ingestion, retrieval, guardrails and MCP."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


@dataclass(slots=True)
class Document:
    """A source file after loading, before chunking."""

    doc_id: str
    source_path: str
    title: str
    text: str
    doc_type: str = "reference"          # runbook | rca | reference | incident_log
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def services(self) -> list[str]:
        raw = self.metadata.get("services") or []
        return [str(s).lower() for s in raw]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Chunk:
    """Retrieval unit. ``section`` keeps citations pointing at a heading."""

    chunk_id: str
    doc_id: str
    source_path: str
    title: str
    text: str
    ordinal: int = 0
    section: str = ""
    doc_type: str = "reference"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def citation(self) -> str:
        where = f"{self.title}"
        if self.section:
            where += f" > {self.section}"
        return f"{where} ({self.source_path})"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        meta = payload.get("metadata") or {}
        cleaned: dict[str, Any] = {}
        for key, value in meta.items():
            if hasattr(value, "isoformat") and not isinstance(value, (str, bytes)):
                cleaned[key] = value.isoformat()
            else:
                cleaned[key] = value
        payload["metadata"] = cleaned
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Chunk:
        known = {f for f in cls.__slots__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in payload.items() if k in known})

    @staticmethod
    def make_id(doc_id: str, ordinal: int, text: str) -> str:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        return f"{doc_id}::{ordinal:04d}::{digest}"


@dataclass(slots=True)
class ScoredChunk:
    """A chunk plus the provenance of how it was retrieved."""

    chunk: Chunk
    score: float
    source: str = "hybrid"               # bm25 | vector | hybrid | rerank
    components: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk.chunk_id,
            "title": self.chunk.title,
            "section": self.chunk.section,
            "source_path": self.chunk.source_path,
            "doc_type": self.chunk.doc_type,
            "score": round(self.score, 6),
            "retriever": self.source,
            "components": {k: round(v, 6) for k, v in self.components.items()},
            "text": self.chunk.text,
        }


@dataclass(slots=True)
class Citation:
    chunk_id: str
    title: str
    section: str
    source_path: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Answer:
    """Grounded answer returned by the RAG pipeline."""

    question: str
    answer: str
    citations: list[Citation] = field(default_factory=list)
    confidence: float = 0.0
    generator: str = "extractive"
    grounded: bool = True
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "citations": [c.to_dict() for c in self.citations],
            "confidence": round(self.confidence, 4),
            "generator": self.generator,
            "grounded": self.grounded,
            "warnings": list(self.warnings),
        }


class Classification(str, Enum):
    READ_ONLY = "read_only"
    MUTATING = "mutating"
    FORBIDDEN = "forbidden"


class Mode(str, Enum):
    READ_ONLY = "read_only"
    GUARDED = "guarded"
    BREAK_GLASS = "break_glass"


@dataclass(slots=True)
class ToolCall:
    """A requested tool invocation, before the policy engine has judged it."""

    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    actor: str = "mcp-client"
    session_id: str = "local"
    reason: str = ""
    approval_token: str | None = None
    confirm: bool = False               # explicit opt out of dry-run

    def redacted_arguments(self) -> dict[str, Any]:
        return {k: ("***" if k in {"approval_token", "token"} else v) for k, v in self.arguments.items()}


@dataclass(slots=True)
class Decision:
    """Policy verdict. ``dry_run`` is advisory to the adapter, not optional."""

    allowed: bool
    tool: str
    classification: Classification
    reason: str = ""
    dry_run: bool = False
    rule: str = ""
    mode: Mode = Mode.READ_ONLY

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "tool": self.tool,
            "classification": self.classification.value,
            "reason": self.reason,
            "dry_run": self.dry_run,
            "rule": self.rule,
            "mode": self.mode.value,
        }


class PolicyViolation(RuntimeError):
    """Raised when a tool call is refused by the guardrails."""

    def __init__(self, decision: Decision) -> None:
        super().__init__(f"{decision.tool}: {decision.reason}")
        self.decision = decision


@dataclass(slots=True)
class ToolResult:
    """Uniform envelope every ops adapter returns."""

    tool: str
    ok: bool
    output: Any = None
    decision: Decision | None = None
    simulated: bool = False
    duration_ms: int = 0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "ok": self.ok,
            "simulated": self.simulated,
            "duration_ms": self.duration_ms,
            "decision": self.decision.to_dict() if self.decision else None,
            "output": self.output,
            "error": self.error,
        }
