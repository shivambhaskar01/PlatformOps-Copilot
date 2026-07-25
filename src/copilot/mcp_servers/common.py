"""Shared wiring for the MCP servers.

One process-wide :class:`Runtime` holds the retriever, policy engine, audit log
and adapters. Building them lazily matters for stdio servers: a client expects
the initialize handshake to return promptly, and loading an index or an
embedding model can take seconds.
"""

from __future__ import annotations

import os
from typing import Any, Callable

from copilot.config import Settings, load_settings
from copilot.guardrails.audit import AuditLog
from copilot.guardrails.policy import PolicyEngine
from copilot.guardrails.redaction import Redactor
from copilot.logging_setup import configure_logging, get_logger
from copilot.models import ToolResult

_LOG = get_logger(__name__)

MCP_IMPORT_HINT = (
    "the 'mcp' package is required to serve MCP: pip install 'mcp>=1.2.0' "
    "(or pip install -e '.[mcp]')"
)


def require_fastmcp() -> Any:
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore import-not-found
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise SystemExit(MCP_IMPORT_HINT) from exc
    return FastMCP


def read_only_annotations(title: str) -> Any:
    """Advertise read-only intent to the client so it can skip confirmation UI."""
    try:
        from mcp.types import ToolAnnotations  # type: ignore import-not-found
    except ImportError:  # pragma: no cover
        return None
    return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def mutating_annotations(title: str, destructive: bool = True) -> Any:
    try:
        from mcp.types import ToolAnnotations  # type: ignore import-not-found
    except ImportError:  # pragma: no cover
        return None
    return ToolAnnotations(
        title=title, readOnlyHint=False, destructiveHint=destructive, idempotentHint=False, openWorldHint=False
    )


class Runtime:
    """Lazily constructed shared dependencies."""

    def __init__(self, settings: Settings | None = None, session_id: str | None = None) -> None:
        self.settings = settings or load_settings()
        self.session_id = session_id or f"mcp-{os.getpid()}"
        self.redactor = Redactor()
        self.policy = PolicyEngine()
        self.audit = AuditLog(settings=self.settings, redactor=self.redactor)
        self._rag: Any = None
        self._retriever: Any = None
        self._k8s: Any = None
        self._terraform: Any = None
        self._cicd: Any = None
        self._orchestrator: Any = None

    # ------------------------------------------------------------------ lazies
    @property
    def retriever(self) -> Any:
        if self._retriever is None:
            from copilot.retrieval.hybrid import HybridRetriever

            self._retriever = HybridRetriever(self.settings)
            if not self._retriever.ready:
                _LOG.warning("knowledge base is empty; run 'copilot ingest' before querying")
        return self._retriever

    @property
    def rag(self) -> Any:
        if self._rag is None:
            from copilot.rag.pipeline import RagPipeline

            self._rag = RagPipeline(
                settings=self.settings, retriever=self.retriever, redactor=self.redactor, audit=self.audit
            )
        return self._rag

    def _adapter_kwargs(self) -> dict[str, Any]:
        return {
            "settings": self.settings,
            "policy": self.policy,
            "audit": self.audit,
            "redactor": self.redactor,
            "session_id": self.session_id,
        }

    @property
    def k8s(self) -> Any:
        if self._k8s is None:
            from copilot.ops.kubernetes import KubernetesOps

            self._k8s = KubernetesOps(**self._adapter_kwargs())
        return self._k8s

    @property
    def terraform(self) -> Any:
        if self._terraform is None:
            from copilot.ops.terraform import TerraformOps

            self._terraform = TerraformOps(**self._adapter_kwargs())
        return self._terraform

    @property
    def cicd(self) -> Any:
        if self._cicd is None:
            from copilot.ops.cicd import CicdOps

            self._cicd = CicdOps(**self._adapter_kwargs())
        return self._cicd

    @property
    def orchestrator(self) -> Any:
        if self._orchestrator is None:
            from copilot.agent.orchestrator import Orchestrator

            self._orchestrator = Orchestrator(
                settings=self.settings, rag=self.rag, policy=self.policy, audit=self.audit, session_id=self.session_id
            )
        return self._orchestrator


_RUNTIME: Runtime | None = None


def runtime() -> Runtime:
    global _RUNTIME
    if _RUNTIME is None:
        configure_logging()
        _RUNTIME = Runtime()
    return _RUNTIME


def envelope(result: ToolResult) -> dict[str, Any]:
    """Uniform tool payload.

    Denials are returned as data with ``ok: false`` rather than raised: the model
    needs to read the reason and adapt (ask for approval, pick another tool)
    instead of seeing an opaque transport error.
    """
    payload = result.to_dict()
    decision = payload.get("decision") or {}
    payload["policy"] = {
        "allowed": decision.get("allowed"),
        "classification": decision.get("classification"),
        "rule": decision.get("rule"),
        "mode": decision.get("mode"),
        "dry_run": decision.get("dry_run"),
        "reason": decision.get("reason"),
    }
    payload.pop("decision", None)
    return payload


def build_server(name: str, instructions: str) -> Any:
    FastMCP = require_fastmcp()
    return FastMCP(name=name, instructions=instructions, log_level="WARNING")


def serve(server: Any, transport: str = "stdio") -> None:
    _LOG.info("serving MCP over %s", transport)
    server.run(transport=transport)  # type: ignore[arg-type]


def register_prompts(server: Any, names: list[str] | None = None) -> None:
    """Expose shared prompt templates as MCP prompts."""
    from copilot.llm.prompts import MCP_PROMPTS

    for prompt_name, spec in MCP_PROMPTS.items():
        if names and prompt_name not in names:
            continue
        _register_prompt(server, prompt_name, spec["description"], spec["template"])


def _register_prompt(server: Any, name: str, description: str, template: str) -> None:
    import re

    fields = sorted(set(re.findall(r"\{(\w+)\}", template)))

    def render(**kwargs: str) -> str:
        values = {field: kwargs.get(field) or f"<{field} not provided>" for field in fields}
        return template.format(**values)

    # FastMCP derives the prompt's arguments from the signature, so build one.
    render.__name__ = name
    render.__doc__ = description
    params = ", ".join(f"{f}: str = ''" for f in fields)
    namespace: dict[str, Any] = {"_render": render}
    exec(  # noqa: S102 - fixed template text from our own module, not user input
        f"def {name}({params}) -> str:\n"
        f"    return _render({', '.join(f'{f}={f}' for f in fields)})\n",
        namespace,
    )
    fn: Callable[..., str] = namespace[name]
    fn.__doc__ = description
    server.prompt(name=name, description=description)(fn)
