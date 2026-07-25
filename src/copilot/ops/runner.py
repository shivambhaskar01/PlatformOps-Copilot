"""Shared execution plumbing for ops adapters.

Non-negotiables enforced here rather than in each adapter:

* A tool body only runs after :class:`PolicyEngine` returned an allow.
* Commands are executed as argument vectors, never through a shell, so a
  namespace like ``foo; rm -rf /`` cannot become a second command. Arguments are
  additionally pattern-validated by the policy engine before reaching this point.
* Every outcome is appended to the hash-chained audit log, including denials and
  exceptions.
* Outputs are scrubbed of secrets before leaving the process.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from copilot.config import Settings, load_settings
from copilot.guardrails.audit import AuditLog
from copilot.guardrails.policy import PolicyEngine
from copilot.guardrails.redaction import Redactor
from copilot.logging_setup import get_logger
from copilot.models import Decision, PolicyViolation, ToolCall, ToolResult

_LOG = get_logger(__name__)

DEFAULT_TIMEOUT = 60


@dataclass(slots=True)
class CommandResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: int

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def binary_available(name: str) -> bool:
    return shutil.which(name) is not None


def run_command(argv: Sequence[str], timeout: int = DEFAULT_TIMEOUT, cwd: str | None = None) -> CommandResult:
    """Execute an argv list without a shell."""
    started = time.perf_counter()
    try:
        completed = subprocess.run(  # noqa: S603 - argv form, no shell, args policy-validated
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
        return CommandResult(
            argv=list(argv),
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
    except FileNotFoundError as exc:
        return CommandResult(list(argv), 127, "", f"binary not found: {exc}", int((time.perf_counter() - started) * 1000))
    except subprocess.TimeoutExpired:
        return CommandResult(
            list(argv), 124, "", f"timed out after {timeout}s", int((time.perf_counter() - started) * 1000)
        )


@dataclass
class ToolRunner:
    """Policy + audit wrapper shared by all adapters."""

    settings: Settings | None = None
    policy: PolicyEngine | None = None
    audit: AuditLog | None = None
    redactor: Redactor | None = None
    required_binary: str = ""
    session_id: str = "local"
    _simulate: bool | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.settings = self.settings or load_settings()
        self.policy = self.policy or PolicyEngine()
        self.redactor = self.redactor if self.redactor is not None else Redactor()
        if self.audit is None:
            self.audit = AuditLog(settings=self.settings, redactor=self.redactor)

    @property
    def simulate(self) -> bool:
        """Serve fixtures instead of touching real infrastructure.

        Explicit ``COPILOT_SIMULATE`` wins; otherwise a missing CLI binary means
        simulate, so the demo path never silently "succeeds" against nothing.
        """
        if self._simulate is None:
            assert self.settings is not None
            override = self.settings.simulate_override
            if override is not None:
                self._simulate = override
            else:
                self._simulate = bool(self.required_binary) and not binary_available(self.required_binary)
                if self._simulate:
                    _LOG.info("%s not on PATH: %s tools run in simulation mode", self.required_binary, type(self).__name__)
        return self._simulate

    def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        body: Callable[[Decision], Any],
        *,
        actor: str = "mcp-client",
        reason: str = "",
        approval_token: str | None = None,
        confirm: bool = False,
    ) -> ToolResult:
        assert self.policy is not None and self.audit is not None and self.redactor is not None
        call = ToolCall(
            tool=tool,
            arguments=dict(arguments or {}),
            actor=actor,
            session_id=self.session_id,
            reason=reason,
            approval_token=approval_token or os.environ.get("COPILOT_APPROVAL_TOKEN_INLINE") or None,
            confirm=confirm,
        )
        started = time.perf_counter()
        try:
            decision = self.policy.authorize(call)
        except PolicyViolation as violation:
            self.audit.log_decision(call, violation.decision)
            result = ToolResult(
                tool=tool,
                ok=False,
                decision=violation.decision,
                error=violation.decision.reason,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            self.audit.log_result(result)
            return result

        self.audit.log_decision(call, decision)
        try:
            output = body(decision)
            result = ToolResult(
                tool=tool,
                ok=True,
                output=self.redactor.scrub(output),
                decision=decision,
                simulated=self.simulate,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - surface failures as data, never as a stack trace to the client
            _LOG.exception("tool %s failed", tool)
            result = ToolResult(
                tool=tool,
                ok=False,
                decision=decision,
                simulated=self.simulate,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        self.audit.log_result(result)
        return result

    # ------------------------------------------------------------------ helper
    def fixture_dir(self, *parts: str) -> str:
        assert self.settings is not None
        return str(self.settings.root.joinpath("fixtures", *parts))
