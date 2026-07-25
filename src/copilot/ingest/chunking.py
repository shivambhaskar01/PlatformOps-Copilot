"""Chunking strategies.

Runbooks are structured documents: the heading a step lives under carries most
of its meaning ("Rollback" vs "Verification"). ``markdown_aware`` therefore
splits on headings first and only then packs text to the size budget, keeping
the heading path in chunk metadata so a citation names a section rather than an
offset. The other strategies exist for comparison in the eval harness.
"""

from __future__ import annotations

import re
from typing import Callable, Iterable

from copilot.models import Chunk, Document

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
_SPLIT_LADDER = ["\n\n", "\n", ". ", " "]


def _normalise(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def fixed_chunks(text: str, size: int, overlap: int) -> list[str]:
    """Character windows with overlap. Cheap baseline; splits mid-sentence."""
    text = _normalise(text)
    if not text:
        return []
    step = max(size - overlap, 1)
    return [text[i : i + size] for i in range(0, len(text), step) if text[i : i + size].strip()]


def recursive_chunks(text: str, size: int, overlap: int) -> list[str]:
    """Split on the largest separator that fits, then pack with overlap."""
    text = _normalise(text)
    if not text:
        return []
    pieces = _recursive_split(text, size, 0)
    return _pack(pieces, size, overlap)


def _recursive_split(text: str, size: int, depth: int) -> list[str]:
    if len(text) <= size or depth >= len(_SPLIT_LADDER):
        return [text] if text.strip() else []
    sep = _SPLIT_LADDER[depth]
    parts = text.split(sep)
    out: list[str] = []
    for part in parts:
        piece = part if sep == " " else part + sep.rstrip("\n") if sep.strip() else part
        if len(piece) > size:
            out.extend(_recursive_split(piece, size, depth + 1))
        elif piece.strip():
            out.append(piece)
    return out


def sentence_chunks(text: str, size: int, overlap: int) -> list[str]:
    text = _normalise(text)
    if not text:
        return []
    sentences = [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]
    return _pack(sentences, size, overlap)


def _pack(pieces: Iterable[str], size: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current}\n{piece}".strip() if current else piece.strip()
        if len(candidate) <= size or not current:
            current = candidate
        else:
            chunks.append(current)
            tail = current[-overlap:] if overlap > 0 else ""
            current = f"{tail}\n{piece}".strip() if tail else piece.strip()
    if current.strip():
        chunks.append(current)
    return chunks


def markdown_sections(
    text: str, heading_levels: Iterable[int] = (1, 2, 3)
) -> list[tuple[str, str]]:
    """Return ``(heading_path, body)`` pairs, preserving heading hierarchy."""
    levels = set(heading_levels)
    lines = _normalise(text).split("\n")
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            sections.append((" > ".join(h for _, h in stack), body))
        buffer.clear()

    in_fence = False
    for line in lines:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            buffer.append(line)
            continue
        match = _HEADING.match(line) if not in_fence else None
        if match and len(match.group(1)) in levels:
            flush()
            level = len(match.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, match.group(2).strip()))
        else:
            buffer.append(line)
    flush()
    return sections


def markdown_aware_chunks(
    text: str, size: int, overlap: int, heading_levels: Iterable[int] = (1, 2, 3)
) -> list[tuple[str, str]]:
    """Section-scoped chunks: ``(section_path, chunk_text)``."""
    out: list[tuple[str, str]] = []
    sections = markdown_sections(text, heading_levels)
    if not sections:
        return [("", c) for c in recursive_chunks(text, size, overlap)]
    for section, body in sections:
        for piece in recursive_chunks(body, size, overlap) or [body]:
            out.append((section, piece))
    return out


Chunker = Callable[[str, int, int], list[str]]

_STRATEGIES: dict[str, Chunker] = {
    "fixed": fixed_chunks,
    "recursive": recursive_chunks,
    "sentence": sentence_chunks,
}


def get_chunker(strategy: str) -> Chunker:
    try:
        return _STRATEGIES[strategy]
    except KeyError:
        raise ValueError(
            f"unknown chunking strategy {strategy!r}; choose from "
            f"{sorted([*_STRATEGIES, 'markdown_aware'])}"
        ) from None


def chunk_document(
    document: Document,
    strategy: str = "markdown_aware",
    chunk_size: int = 900,
    chunk_overlap: int = 150,
    min_chunk_size: int = 120,
    heading_levels: Iterable[int] = (1, 2, 3),
) -> list[Chunk]:
    """Chunk one document, dropping fragments too small to be useful.

    A fragment below ``min_chunk_size`` is merged into the previous chunk of the
    same section instead of being emitted, which stops single-line headings from
    polluting retrieval with near-empty matches.
    """
    if strategy == "markdown_aware":
        pairs = markdown_aware_chunks(document.text, chunk_size, chunk_overlap, heading_levels)
    else:
        pairs = [("", piece) for piece in get_chunker(strategy)(document.text, chunk_size, chunk_overlap)]

    merged: list[tuple[str, str]] = []
    for section, piece in pairs:
        piece = piece.strip()
        if not piece:
            continue
        if len(piece) < min_chunk_size and merged:
            # Prefer same-section merge; otherwise fold into the previous chunk so
            # orphan headings and one-liners do not pollute retrieval.
            prev_section, prev_text = merged[-1]
            if prev_section == section or len(piece) < min_chunk_size // 2:
                merged[-1] = (prev_section, f"{prev_text}\n{piece}")
            else:
                merged.append((section, piece))
        else:
            merged.append((section, piece))

    chunks: list[Chunk] = []
    for ordinal, (section, piece) in enumerate(merged):
        header = f"{document.title}" + (f" — {section}" if section else "")
        # Prepending the heading path is a cheap, large win for both BM25 and
        # embeddings: the chunk becomes self-describing out of context.
        body = f"{header}\n\n{piece}" if section else piece
        chunks.append(
            Chunk(
                chunk_id=Chunk.make_id(document.doc_id, ordinal, body),
                doc_id=document.doc_id,
                source_path=document.source_path,
                title=document.title,
                text=body,
                ordinal=ordinal,
                section=section,
                doc_type=document.doc_type,
                metadata={
                    **document.metadata,
                    "chunk_strategy": strategy,
                    "char_len": len(body),
                },
            )
        )
    return chunks


def chunk_documents(documents: Iterable[Document], **kwargs: object) -> list[Chunk]:
    chunks: list[Chunk] = []
    for doc in documents:
        chunks.extend(chunk_document(doc, **kwargs))  # type: ignore[arg-type]
    return chunks
