"""Tamper-evident audit trail.

Every policy decision and tool execution is appended to a JSONL file as a hash
chain: ``hash = sha256(prev_hash + canonical_json(payload))``. Deleting or
editing a line breaks verification for every record after it, which is the
property auditors actually care about. Records are scrubbed before they are
written so the audit log never becomes the place secrets leak.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from copilot.config import Settings, load_settings
from copilot.guardrails.redaction import Redactor
from copilot.logging_setup import get_logger

_LOG = get_logger(__name__)

GENESIS_HASH = "0" * 64


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def record_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + _canonical(payload)).encode("utf-8")).hexdigest()


@dataclass(slots=True)
class VerificationResult:
    ok: bool
    records: int
    first_bad_line: int | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "records": self.records,
            "first_bad_line": self.first_bad_line,
            "detail": self.detail,
        }


class AuditLog:
    """Append-only, hash-chained event log."""

    def __init__(
        self,
        path: str | Path | None = None,
        settings: Settings | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        settings = settings or load_settings()
        self.path = Path(path) if path else settings.path("audit.path", ".data/audit/audit.jsonl")
        self.redactor = redactor if redactor is not None else Redactor()
        self._redact = bool(settings.get("audit.redact_secrets", True))
        self._chain = bool(settings.get("audit.hash_chain", True))
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ write
    def append(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = self.redactor.scrub(payload) if self._redact else payload
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            "pid": os.getpid(),
            "payload": body,
        }
        with self._lock:
            prev = self._last_hash()
            record["prev_hash"] = prev
            record["hash"] = record_hash(prev, {k: v for k, v in record.items() if k != "hash"})
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str) + "\n")
        _LOG.debug("audit %s -> %s", event, record["hash"][:12])
        return record

    def log_decision(self, tool_call: Any, decision: Any) -> dict[str, Any]:
        return self.append(
            "policy_decision",
            {
                "tool": decision.tool,
                "actor": getattr(tool_call, "actor", "unknown"),
                "session_id": getattr(tool_call, "session_id", "unknown"),
                "arguments": getattr(tool_call, "redacted_arguments", lambda: {})(),
                "reason_given": getattr(tool_call, "reason", ""),
                "decision": decision.to_dict(),
            },
        )

    def log_result(self, result: Any) -> dict[str, Any]:
        payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        # Tool stdout can be large; keep the trail queryable, not archival.
        output = payload.get("output")
        if isinstance(output, str) and len(output) > 4000:
            payload["output"] = output[:4000] + f"... [truncated {len(output) - 4000} chars]"
        return self.append("tool_result", payload)

    def log_answer(self, question: str, answer: Any, retrieval_meta: dict[str, Any]) -> dict[str, Any]:
        return self.append(
            "rag_answer",
            {
                "question": question,
                "confidence": getattr(answer, "confidence", None),
                "generator": getattr(answer, "generator", None),
                "citations": [c.to_dict() for c in getattr(answer, "citations", [])],
                "retrieval": retrieval_meta,
            },
        )

    # ------------------------------------------------------------------- read
    def _last_hash(self) -> str:
        if not self._chain or not self.path.is_file():
            return GENESIS_HASH
        last = GENESIS_HASH
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    last = json.loads(line).get("hash", last)
                except json.JSONDecodeError:
                    _LOG.warning("skipping malformed audit line while reading chain head")
        return last

    def iter_records(self) -> Iterator[dict[str, Any]]:
        if not self.path.is_file():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    yield {"_malformed": line}

    def tail(self, limit: int = 20) -> list[dict[str, Any]]:
        records = list(self.iter_records())
        return records[-limit:]

    def verify(self) -> VerificationResult:
        prev = GENESIS_HASH
        count = 0
        for lineno, record in enumerate(self.iter_records(), start=1):
            count += 1
            if "_malformed" in record:
                return VerificationResult(False, count, lineno, "malformed JSON line")
            stored = record.get("hash")
            claimed_prev = record.get("prev_hash")
            if claimed_prev != prev:
                return VerificationResult(
                    False, count, lineno, f"prev_hash mismatch (expected {prev[:12]}…)"
                )
            recomputed = record_hash(prev, {k: v for k, v in record.items() if k != "hash"})
            if recomputed != stored:
                return VerificationResult(False, count, lineno, "record hash mismatch: content edited")
            prev = str(stored)
        return VerificationResult(True, count, None, "chain intact")
