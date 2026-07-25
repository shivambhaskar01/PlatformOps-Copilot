"""Orchestrator.

The loop is deliberately not "let the model decide what to run". It is:

1. Classify intent and extract entities (namespace, workload, signature).
2. Retrieve. The runbook's own front matter supplies the namespace and workload
   when the operator did not, so the corpus - not the model - decides where the
   tools point.
3. Collect evidence with read-only tools only. Every call still goes through the
   policy engine and lands in the audit log.
4. Answer, grounded in retrieval plus the collected evidence.
5. Propose mutating actions as a *plan*: each entry is pre-evaluated against
   policy so the operator sees exactly what would be required to run it. Nothing
   mutating is ever executed inside a turn.

Step 5 is where MTTR actually moves: the operator gets the runbook, the live
evidence and a pre-authorised next command in one response instead of three
tools and a wiki search.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from copilot.config import Settings, load_settings
from copilot.guardrails.audit import AuditLog
from copilot.guardrails.policy import PolicyEngine
from copilot.guardrails.redaction import Redactor
from copilot.logging_setup import get_logger
from copilot.models import Answer, ToolCall, ToolResult
from copilot.ops.cicd import CicdOps
from copilot.ops.kubernetes import KubernetesOps
from copilot.ops.terraform import TerraformOps
from copilot.rag.pipeline import RagPipeline
from copilot.retrieval.hybrid import RetrievalResult

_LOG = get_logger(__name__)

Intent = Literal["incident_triage", "change_review", "pipeline_status", "knowledge"]

_INTENT_PATTERNS: list[tuple[Intent, re.Pattern[str]]] = [
    (
        "incident_triage",
        re.compile(
            r"\b(crashloop|oomkill\w*|restart\w*|5\d\d|latency|down|failing|unhealthy|degraded|alert|paging|incident|"
            r"not ready|pending|evicted|throttl\w*|timeout)\b",
            re.I,
        ),
    ),
    ("change_review", re.compile(r"\b(terraform|tf plan|plan|module|drift|iam|security group|infrastructure change)\b", re.I)),
    ("pipeline_status", re.compile(r"\b(pipeline|workflow|ci|cd|deploy(?:ment)? run|build|rollback release|actions)\b", re.I)),
]

_NAMESPACE_HINT = re.compile(r"\b(?:namespace|ns)[=: ]+([a-z0-9][-a-z0-9]*)\b", re.I)
_WORKLOAD_HINT = re.compile(r"\b([a-z][a-z0-9]*(?:-[a-z0-9]+)+)\b")
_SIGNATURE = re.compile(
    r"\b(OOMKilled|CrashLoopBackOff|ImagePullBackOff|CreateContainerConfigError|Evicted|ProgressDeadlineExceeded|"
    r"5\d\d|ErrImagePull|Pending|FailedScheduling)\b",
    re.I,
)


@dataclass
class ProposedAction:
    tool: str
    arguments: dict[str, Any]
    rationale: str
    classification: str
    allowed_now: bool
    blocking_reason: str
    requires: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "arguments": self.arguments,
            "rationale": self.rationale,
            "classification": self.classification,
            "allowed_now": self.allowed_now,
            "blocking_reason": self.blocking_reason,
            "requires": self.requires,
        }


@dataclass
class AgentRun:
    question: str
    intent: str
    entities: dict[str, Any]
    answer: Answer
    retrieval: RetrievalResult
    evidence: list[ToolResult] = field(default_factory=list)
    proposed_actions: list[ProposedAction] = field(default_factory=list)
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "intent": self.intent,
            "entities": self.entities,
            "answer": self.answer.to_dict(),
            "retrieval": {
                "method": self.retrieval.method,
                "meta": self.retrieval.meta,
                "timings_ms": self.retrieval.timings_ms,
                "hits": [
                    {
                        "title": r.chunk.title,
                        "section": r.chunk.section,
                        "path": r.chunk.source_path,
                        "score": round(r.score, 4),
                    }
                    for r in self.retrieval.results
                ],
            },
            "evidence": [e.to_dict() for e in self.evidence],
            "proposed_actions": [a.to_dict() for a in self.proposed_actions],
            "duration_ms": self.duration_ms,
        }

    def render(self) -> str:
        lines = [
            f"intent      : {self.intent}",
            f"entities    : {self.entities or '-'}",
            f"confidence  : {self.answer.confidence:.2f} ({self.answer.generator})",
            "",
            self.answer.answer,
            "",
        ]
        if self.evidence:
            lines.append("EVIDENCE (read-only, policy-checked)")
            for item in self.evidence:
                status = "ok" if item.ok else f"failed: {item.error}"
                sim = " [simulated]" if item.simulated else ""
                lines.append(f"  - {item.tool}{sim}: {status}")
            lines.append("")
        if self.proposed_actions:
            lines.append("PROPOSED ACTIONS (not executed)")
            for action in self.proposed_actions:
                gate = "ready" if action.allowed_now else f"blocked: {action.blocking_reason}"
                lines.append(f"  - {action.tool} {action.arguments} [{action.classification}] -> {gate}")
                lines.append(f"    why: {action.rationale}")
            lines.append("")
        if self.answer.citations:
            lines.append("CITATIONS")
            for i, citation in enumerate(self.answer.citations, start=1):
                section = f" > {citation.section}" if citation.section else ""
                lines.append(f"  [{i}] {citation.title}{section} — {citation.source_path}")
        if self.answer.warnings:
            lines.append("")
            lines.append("WARNINGS")
            lines.extend(f"  ! {w}" for w in self.answer.warnings)
        return "\n".join(lines)


class Orchestrator:
    def __init__(
        self,
        settings: Settings | None = None,
        rag: RagPipeline | None = None,
        policy: PolicyEngine | None = None,
        audit: AuditLog | None = None,
        session_id: str = "agent",
    ) -> None:
        self.settings = settings or load_settings()
        self.policy = policy or PolicyEngine()
        redactor = Redactor()
        self.audit = audit or AuditLog(settings=self.settings, redactor=redactor)
        self.rag = rag or RagPipeline(settings=self.settings, redactor=redactor, audit=self.audit)
        shared = {
            "settings": self.settings,
            "policy": self.policy,
            "audit": self.audit,
            "redactor": redactor,
            "session_id": session_id,
        }
        self.k8s = KubernetesOps(**shared)
        self.terraform = TerraformOps(**shared)
        self.cicd = CicdOps(**shared)

    # ------------------------------------------------------------ classification
    def classify(self, question: str) -> Intent:
        for intent, pattern in _INTENT_PATTERNS:
            if pattern.search(question):
                return intent
        return "knowledge"

    def extract_entities(self, question: str, retrieval: RetrievalResult | None = None) -> dict[str, Any]:
        allowed_ns = set((self.policy.policy.get("kubernetes") or {}).get("allowed_namespaces") or [])
        entities: dict[str, Any] = {}

        explicit_ns = _NAMESPACE_HINT.search(question)
        if explicit_ns and explicit_ns.group(1) in allowed_ns:
            entities["namespace"] = explicit_ns.group(1)
        else:
            for token in re.findall(r"[a-z0-9][-a-z0-9]*", question.lower()):
                if token in allowed_ns:
                    entities["namespace"] = token
                    break

        workloads = [w for w in _WORKLOAD_HINT.findall(question.lower()) if not w.startswith("read-")]
        if workloads:
            entities["workload"] = workloads[0]

        signature = _SIGNATURE.search(question)
        if signature:
            entities["signature"] = signature.group(1)

        # Fall back to the retrieved runbook's front matter: it declares the
        # namespace and service it applies to, which is more trustworthy than
        # guessing from prose.
        if retrieval and retrieval.results:
            for scored in retrieval.results:
                meta = scored.chunk.metadata or {}
                if "namespace" not in entities and meta.get("namespace") in allowed_ns:
                    entities["namespace"] = meta["namespace"]
                    entities.setdefault("namespace_source", scored.chunk.source_path)
                services = meta.get("services") or []
                if isinstance(services, str):
                    services = [s for s in services.split(",") if s]
                if "workload" not in entities and services:
                    entities["workload"] = str(services[0])
                    entities.setdefault("workload_source", scored.chunk.source_path)
                if "namespace" in entities and "workload" in entities:
                    break
        return entities

    # ------------------------------------------------------------------ evidence
    def _collect_incident_evidence(self, entities: dict[str, Any], budget: int) -> list[ToolResult]:
        namespace = entities.get("namespace")
        workload = entities.get("workload")
        if not namespace:
            return []
        evidence: list[ToolResult] = []
        if workload:
            evidence.append(self.k8s.deployment_health(namespace=namespace, deployment=workload, actor="orchestrator"))
        if len(evidence) < budget:
            evidence.append(self.k8s.get_pods(namespace=namespace, actor="orchestrator"))
        if len(evidence) < budget:
            evidence.append(self.k8s.events(namespace=namespace, actor="orchestrator"))
        # Logs only for a pod the previous calls proved is unhealthy.
        if len(evidence) < budget:
            pod = _first_unhealthy_pod(evidence)
            if pod:
                evidence.append(self.k8s.pod_logs(namespace=namespace, pod=pod, lines=60, actor="orchestrator"))
        return evidence[:budget]

    def _collect_change_evidence(self, budget: int) -> list[ToolResult]:
        evidence = [
            self.terraform.plan_summary(actor="orchestrator"),
            self.terraform.policy_check(actor="orchestrator"),
        ]
        if budget > 2:
            evidence.append(self.terraform.fmt_check(actor="orchestrator"))
        return evidence[:budget]

    def _collect_pipeline_evidence(self, budget: int) -> list[ToolResult]:
        return [self.cicd.run_status(limit=5, actor="orchestrator"), self.cicd.list_workflows(actor="orchestrator")][:budget]

    # ------------------------------------------------------------------ planning
    def _propose(self, intent: str, entities: dict[str, Any], evidence: list[ToolResult]) -> list[ProposedAction]:
        proposals: list[tuple[str, dict[str, Any], str]] = []
        namespace = entities.get("namespace")
        workload = entities.get("workload")

        if intent == "incident_triage" and namespace and workload:
            previous = _previous_healthy_revision(evidence)
            if previous is not None:
                proposals.append(
                    (
                        "cicd_rollback_release",
                        {"workflow": "rollback.yml", "service": workload, "target_revision": str(previous), "environment": "staging"},
                        f"deployment health shows the current revision never became ready; revision {previous} was the last healthy one",
                    )
                )
            if _has_oom(evidence):
                proposals.append(
                    (
                        "k8s_scale_deployment",
                        {"namespace": namespace, "deployment": workload, "replicas": 4},
                        "OOMKilled pods indicate a per-pod memory ceiling; reducing replica pressure buys headroom "
                        "while the limit change is reviewed (a limit increase itself belongs in Terraform)",
                    )
                )
            proposals.append(
                (
                    "k8s_rollout_restart",
                    {"namespace": namespace, "deployment": workload},
                    "restart clears a wedged process but loses the crash evidence; take logs first",
                )
            )
        elif intent == "change_review":
            proposals.append(
                (
                    "cicd_trigger_workflow",
                    {"workflow": "ci.yml", "ref": "main"},
                    "re-run validation after the plan findings are addressed; apply stays with the pipeline",
                )
            )

        actions: list[ProposedAction] = []
        for tool, arguments, rationale in proposals:
            decision = self.policy.evaluate(
                ToolCall(tool=tool, arguments=arguments, actor="orchestrator", session_id="plan-preview")
            )
            requires: list[str] = []
            if decision.classification.value == "mutating":
                requires.append("approval token (COPILOT_APPROVAL_TOKEN)")
                requires.append("reason referencing an INC/CHG id")
                if self.policy.mode.value == "read_only":
                    requires.append("COPILOT_MODE=guarded")
            actions.append(
                ProposedAction(
                    tool=tool,
                    arguments=arguments,
                    rationale=rationale,
                    classification=decision.classification.value,
                    allowed_now=decision.allowed,
                    blocking_reason="" if decision.allowed else decision.reason,
                    requires=requires,
                )
            )
        return actions

    # ---------------------------------------------------------------------- run
    def run(self, question: str, method: str = "hybrid_rerank", collect_evidence: bool = True) -> AgentRun:
        started = time.perf_counter()
        intent = self.classify(question)
        retrieval = self.rag.retriever.retrieve(question, method=method)  # type: ignore[union-attr]
        entities = self.extract_entities(question, retrieval)
        budget = int(self.settings.get("agent.max_tool_calls_per_turn", 4))

        evidence: list[ToolResult] = []
        if collect_evidence and self.settings.get("agent.auto_execute_read_only", True):
            if intent == "incident_triage":
                evidence = self._collect_incident_evidence(entities, budget)
            elif intent == "change_review":
                evidence = self._collect_change_evidence(budget)
            elif intent == "pipeline_status":
                evidence = self._collect_pipeline_evidence(budget)

        operational_context = _render_evidence(evidence)
        answer, retrieval = self.rag.answer(question, method=method, operational_context=operational_context)  # type: ignore[arg-type]
        actions = self._propose(intent, entities, evidence)

        run = AgentRun(
            question=question,
            intent=intent,
            entities=entities,
            answer=answer,
            retrieval=retrieval,
            evidence=evidence,
            proposed_actions=actions,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        self.audit.append(
            "agent_run",
            {
                "question": question,
                "intent": intent,
                "entities": entities,
                "tools_used": [e.tool for e in evidence],
                "proposed": [a.tool for a in actions],
                "confidence": answer.confidence,
            },
        )
        return run


# ----------------------------------------------------------------- helpers
def _render_evidence(evidence: list[ToolResult]) -> str:
    if not evidence:
        return ""
    import json

    blocks: list[str] = []
    for item in evidence:
        if not item.ok:
            blocks.append(f"{item.tool}: FAILED ({item.error})")
            continue
        body = json.dumps(item.output, indent=2, default=str)
        if len(body) > 2500:
            body = body[:2500] + "\n… truncated"
        blocks.append(f"{item.tool}{' [simulated]' if item.simulated else ''}:\n{body}")
    return "\n\n".join(blocks)


def _iter_outputs(evidence: list[ToolResult]) -> list[dict[str, Any]]:
    return [e.output for e in evidence if e.ok and isinstance(e.output, dict)]


def _first_unhealthy_pod(evidence: list[ToolResult]) -> str | None:
    for output in _iter_outputs(evidence):
        for name in output.get("crashlooping_pods") or []:
            return str(name)
        for name in output.get("oomkilled_pods") or []:
            return str(name)
        for pod in output.get("pods") or []:
            if isinstance(pod, dict) and pod.get("status") not in (None, "Running"):
                return str(pod.get("name"))
    return None


def _previous_healthy_revision(evidence: list[ToolResult]) -> int | None:
    for output in _iter_outputs(evidence):
        revision = output.get("previous_healthy_revision")
        if isinstance(revision, int):
            return revision
    return None


def _has_oom(evidence: list[ToolResult]) -> bool:
    for output in _iter_outputs(evidence):
        if output.get("oomkilled_pods"):
            return True
        for pod in output.get("pods") or []:
            if isinstance(pod, dict) and pod.get("last_state", {}).get("terminated", {}).get("reason") == "OOMKilled":
                return True
    return False
