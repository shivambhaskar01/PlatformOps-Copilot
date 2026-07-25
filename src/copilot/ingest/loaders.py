"""Loaders for the document types a platform team actually stores.

Markdown/text are handled natively. PDF and DOCX use optional dependencies and
are skipped with a warning when those are absent, so ingestion never hard-fails
in a minimal environment. CSV is flattened into one text record per row, which
keeps incident-log rows individually retrievable.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any, Iterable

import yaml

from copilot.logging_setup import get_logger
from copilot.models import Document

_LOG = get_logger(__name__)

_FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "doc"


def doc_id_for(path: Path, root: Path) -> str:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        rel = Path(path.name)
    return slugify(str(rel.with_suffix("")).replace("\\", "/"))


def _infer_doc_type(path: Path, front_matter: dict[str, Any]) -> str:
    declared = front_matter.get("doc_type")
    if declared:
        return str(declared)
    parts = {p.lower() for p in path.parts}
    if "runbooks" in parts:
        return "runbook"
    if "rcas" in parts or "postmortems" in parts:
        return "rca"
    if "incidents" in parts:
        return "incident_log"
    return "reference"


def _parse_front_matter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONT_MATTER.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        _LOG.warning("invalid front matter, ignoring: %s", exc)
        return {}, text[match.end() :]
    if not isinstance(meta, dict):
        meta = {}
    return meta, text[match.end() :]


def _title_from(text: str, path: Path, front_matter: dict[str, Any]) -> str:
    if front_matter.get("title"):
        return str(front_matter["title"])
    heading = _H1.search(text)
    if heading:
        return heading.group(1).strip()
    return path.stem.replace("-", " ").replace("_", " ").title()


def _load_markdown(path: Path, root: Path) -> list[Document]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    front_matter, body = _parse_front_matter(raw)
    title = _title_from(body, path, front_matter)
    return [
        Document(
            doc_id=doc_id_for(path, root),
            source_path=_rel(path, root),
            title=title,
            text=body.strip(),
            doc_type=_infer_doc_type(path, front_matter),
            metadata=_normalise_metadata(front_matter),
        )
    ]


def _load_csv(path: Path, root: Path) -> list[Document]:
    """One document per row: incident rows must be retrievable individually."""
    text = path.read_text(encoding="utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    base_id = doc_id_for(path, root)
    docs: list[Document] = []
    for idx, row in enumerate(reader, start=1):
        cleaned = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        if not any(cleaned.values()):
            continue
        lines = [f"{k}: {v}" for k, v in cleaned.items() if v]
        label = cleaned.get("incident_id") or cleaned.get("id") or f"row-{idx}"
        services = [s.strip() for s in re.split(r"[;,]", cleaned.get("service", "")) if s.strip()]
        docs.append(
            Document(
                doc_id=f"{base_id}-{slugify(label)}",
                source_path=f"{_rel(path, root)}#{label}",
                title=f"{path.stem.replace('-', ' ').title()} {label}",
                text="\n".join(lines),
                doc_type=_infer_doc_type(path, {}),
                metadata=_normalise_metadata({**cleaned, "services": services, "row": idx}),
            )
        )
    return docs


def _load_pdf(path: Path, root: Path) -> list[Document]:
    try:
        from pypdf import PdfReader  # type: ignore import-not-found
    except ImportError:
        _LOG.warning("skipping %s: install the 'docs' extra (pypdf) to ingest PDFs", path.name)
        return []
    reader = PdfReader(str(path))
    pages: list[str] = []
    for page_no, page in enumerate(reader.pages, start=1):
        content = (page.extract_text() or "").strip()
        if content:
            # Page markers survive chunking and become part of the citation.
            pages.append(f"## Page {page_no}\n\n{content}")
    if not pages:
        _LOG.warning("no extractable text in %s (scanned PDF? OCR is out of scope)", path.name)
        return []
    meta = {k: v for k, v in (reader.metadata or {}).items() if isinstance(v, str)}
    title = str(meta.get("/Title") or path.stem).strip() or path.stem
    return [
        Document(
            doc_id=doc_id_for(path, root),
            source_path=_rel(path, root),
            title=title,
            text="\n\n".join(pages),
            doc_type=_infer_doc_type(path, {}),
            metadata={"pages": len(reader.pages), "format": "pdf"},
        )
    ]


def _load_docx(path: Path, root: Path) -> list[Document]:
    try:
        import docx  # type: ignore import-not-found
    except ImportError:
        _LOG.warning("skipping %s: install the 'docs' extra (python-docx) to ingest DOCX", path.name)
        return []
    document = docx.Document(str(path))
    blocks: list[str] = []
    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower()
        if style.startswith("heading"):
            level = "".join(ch for ch in style if ch.isdigit()) or "2"
            blocks.append(f"{'#' * min(int(level), 4)} {text}")
        else:
            blocks.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                blocks.append(" | ".join(cells))
    if not blocks:
        return []
    body = "\n\n".join(blocks)
    return [
        Document(
            doc_id=doc_id_for(path, root),
            source_path=_rel(path, root),
            title=_title_from(body, path, {}),
            text=body,
            doc_type=_infer_doc_type(path, {}),
            metadata={"format": "docx"},
        )
    ]


_LOADERS = {
    ".md": _load_markdown,
    ".markdown": _load_markdown,
    ".txt": _load_markdown,
    ".csv": _load_csv,
    ".pdf": _load_pdf,
    ".docx": _load_docx,
}


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve())).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _jsonable(value: Any) -> Any:
    """Coerce YAML-parsed values (dates, Path, …) into JSON-safe forms."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    # datetime.date / datetime.datetime and anything else with isoformat.
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        return iso()
    return str(value)


def _normalise_metadata(meta: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in meta.items():
        if value is None or value == "":
            continue
        key = str(key).strip().lower().replace(" ", "_")
        if key in {"services", "service", "tags", "owners", "owner"} and isinstance(value, str):
            value = [v.strip() for v in re.split(r"[;,]", value) if v.strip()]
        if key in {"service", "owner"}:
            key = key + "s"
        out[key] = _jsonable(value)
    return out


def load_file(path: str | Path, root: str | Path | None = None) -> list[Document]:
    path = Path(path)
    root = Path(root) if root else path.parent
    loader = _LOADERS.get(path.suffix.lower())
    if loader is None:
        _LOG.debug("no loader for %s", path.name)
        return []
    try:
        return loader(path, root)
    except Exception as exc:  # noqa: BLE001 - one bad file must not abort ingestion
        _LOG.error("failed to load %s: %s", path, exc)
        return []


def iter_source_files(
    roots: Iterable[Path],
    include_extensions: Iterable[str],
    exclude_globs: Iterable[str] = (),
) -> list[Path]:
    allowed = {e.lower() for e in include_extensions}
    excludes = list(exclude_globs)
    found: list[Path] = []
    for root in roots:
        if not root.exists():
            _LOG.warning("corpus root does not exist: %s", root)
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in allowed:
                continue
            posix = path.as_posix()
            if any(path.match(pattern) or _glob_match(posix, pattern) for pattern in excludes):
                continue
            found.append(path)
    return found


def _glob_match(posix_path: str, pattern: str) -> bool:
    import fnmatch

    return fnmatch.fnmatch(posix_path, pattern)


def load_documents(
    roots: Iterable[Path],
    include_extensions: Iterable[str],
    exclude_globs: Iterable[str] = (),
    project_root: Path | None = None,
) -> list[Document]:
    roots = list(roots)
    base = project_root or (roots[0].parent.parent if roots else Path.cwd())
    documents: list[Document] = []
    for path in iter_source_files(roots, include_extensions, exclude_globs):
        documents.extend(load_file(path, base))
    _LOG.info("loaded %d documents from %d roots", len(documents), len(roots))
    return documents
