"""Secret redaction.

Applied at two boundaries:

* every tool output before it is handed back to the MCP client, and
* every prompt before it is sent to the LLM.

Patterns are configuration, not code, so a platform team can extend them
without a release. Invalid regexes are dropped loudly instead of silently
disabling redaction for the whole process.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from copilot.config import load_policy
from copilot.logging_setup import get_logger

_LOG = get_logger(__name__)

_SENSITIVE_KEY_HINTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "authorization",
)


@dataclass(slots=True)
class RedactionHit:
    name: str
    count: int


class Redactor:
    """Compiled, config-driven secret scrubber."""

    def __init__(self, policy: dict[str, Any] | None = None) -> None:
        policy = policy if policy is not None else load_policy()
        section = policy.get("redaction") or {}
        self.enabled: bool = bool(section.get("enabled", True))
        self._patterns: list[tuple[str, re.Pattern[str]]] = []
        for entry in section.get("patterns") or []:
            name = str(entry.get("name", "unnamed"))
            raw = entry.get("regex")
            if not raw:
                continue
            try:
                self._patterns.append((name, re.compile(raw)))
            except re.error as exc:
                _LOG.error("dropping invalid redaction pattern %s: %s", name, exc)

    @property
    def pattern_names(self) -> list[str]:
        return [name for name, _ in self._patterns]

    def scrub_text(self, text: str) -> tuple[str, list[RedactionHit]]:
        if not self.enabled or not text:
            return text, []
        hits: list[RedactionHit] = []
        out = text
        for name, pattern in self._patterns:
            out, count = pattern.subn(lambda _m, n=name: f"[REDACTED:{n}]", out)
            if count:
                hits.append(RedactionHit(name=name, count=count))
        return out, hits

    def scrub(self, value: Any) -> Any:
        """Recursively scrub strings inside dicts/lists/tuples.

        Dict values whose key looks sensitive are masked wholesale, because a
        raw secret value often does not match any pattern on its own.
        """
        if not self.enabled:
            return value
        if isinstance(value, str):
            return self.scrub_text(value)[0]
        if isinstance(value, dict):
            scrubbed: dict[Any, Any] = {}
            for key, item in value.items():
                if isinstance(key, str) and any(h in key.lower() for h in _SENSITIVE_KEY_HINTS):
                    scrubbed[key] = "[REDACTED]" if item not in (None, "") else item
                else:
                    scrubbed[key] = self.scrub(item)
            return scrubbed
        if isinstance(value, list):
            return [self.scrub(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self.scrub(v) for v in value)
        return value

    def contains_secret(self, text: str) -> bool:
        if not self.enabled or not text:
            return False
        return any(pattern.search(text) for _, pattern in self._patterns)
