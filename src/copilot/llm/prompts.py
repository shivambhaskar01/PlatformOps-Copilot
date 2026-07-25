"""Prompt templates.

Two hard constraints are encoded in every template:

* The model may only use the supplied context. An invented kubectl flag during
  an incident is worse than "I don't know".
* Every claim carries a ``[n]`` marker that maps to a retrieved chunk, so a
  reviewer can check the answer against the runbook it came from.
"""

from __future__ import annotations

from typing import Sequence

from copilot.models import ScoredChunk

ANSWER_SYSTEM_PROMPT = """You are Platform Ops Copilot, an SRE assistant for a Kubernetes platform team.

Rules you must not break:
1. Answer only from the CONTEXT block. If the context does not contain the answer, say so explicitly and name what is missing.
2. Cite every factual claim with the bracketed source number, e.g. [2]. Never cite a number that is not in the context.
3. Never invent command flags, resource names, namespaces, thresholds or metric names. Quote them exactly as written in the context.
4. Prefer the least invasive action. Mention rollback or restart only if the context does.
5. Be terse. An operator is reading this during an incident.

Answer format:
- **Assessment**: one or two sentences on the most likely cause.
- **Checks**: read-only commands to confirm, each cited.
- **Mitigation**: ordered steps, each cited. Flag any step that is destructive or requires approval.
- **Verification**: how to confirm recovery, cited.
- **Gaps**: anything the context does not cover. Write "none" if nothing is missing.
"""

RCA_SYSTEM_PROMPT = """You are writing a blameless incident review for a platform engineering team.
Use only the supplied context. Attribute every statement with a bracketed source number.
Never speculate about human intent. If the timeline is incomplete, state which window is unaccounted for.
Sections: Summary, Impact, Timeline, Root cause, Contributing factors, Detection gaps, Action items (each with an owner role, not a person).
"""

CHANGE_REVIEW_SYSTEM_PROMPT = """You are reviewing an infrastructure change for a platform team.
Use only the supplied context: the Terraform plan summary, the policy findings and any retrieved standards.
Classify overall risk as low, medium or high, and justify it against the cited standards.
Call out irreversible operations (resource replacement, deletion, IAM widening, security group opening) explicitly.
End with an explicit "approve" or "block" recommendation and the conditions attached to it.
"""


def format_context(chunks: Sequence[ScoredChunk], max_chars_per_chunk: int = 1600) -> str:
    """Render numbered, attributed context blocks."""
    blocks: list[str] = []
    for i, scored in enumerate(chunks, start=1):
        chunk = scored.chunk
        text = chunk.text.strip()
        if len(text) > max_chars_per_chunk:
            text = text[:max_chars_per_chunk].rstrip() + " …"
        header = f"[{i}] {chunk.title}"
        if chunk.section:
            header += f" — {chunk.section}"
        header += f" (type={chunk.doc_type}, path={chunk.source_path}, score={scored.score:.3f})"
        blocks.append(f"{header}\n{text}")
    return "\n\n---\n\n".join(blocks)


def build_answer_prompt(question: str, chunks: Sequence[ScoredChunk], operational_context: str = "") -> str:
    parts = [f"QUESTION\n{question.strip()}"]
    if operational_context:
        parts.append(
            "LIVE SIGNALS (collected by policy-checked read-only tools; treat as ground truth about current state)\n"
            + operational_context.strip()
        )
    parts.append("CONTEXT\n" + (format_context(chunks) or "(no documents retrieved)"))
    parts.append(
        "Write the answer now. Cite with [n]. If CONTEXT lacks the procedure, say which runbook is missing "
        "instead of guessing."
    )
    return "\n\n".join(parts)


def build_rca_prompt(incident_summary: str, chunks: Sequence[ScoredChunk], signals: str = "") -> str:
    parts = [f"INCIDENT\n{incident_summary.strip()}"]
    if signals:
        parts.append("LIVE SIGNALS\n" + signals.strip())
    parts.append("CONTEXT\n" + (format_context(chunks) or "(no documents retrieved)"))
    parts.append("Produce the incident review now.")
    return "\n\n".join(parts)


def build_change_review_prompt(plan_summary: str, policy_findings: str, chunks: Sequence[ScoredChunk]) -> str:
    return "\n\n".join(
        [
            f"PLAN SUMMARY\n{plan_summary.strip()}",
            f"POLICY FINDINGS\n{policy_findings.strip() or '(none reported)'}",
            "CONTEXT\n" + (format_context(chunks) or "(no standards retrieved)"),
            "Produce the change review now.",
        ]
    )


# Prompts exported over MCP so a client can invoke them as slash commands.
MCP_PROMPTS: dict[str, dict[str, str]] = {
    "incident_triage": {
        "description": "Triage a live alert against runbooks and past RCAs, then propose read-only checks first.",
        "template": (
            "Alert: {alert}\nService: {service}\nNamespace: {namespace}\n\n"
            "Use kb_search to find the matching runbook and any prior RCA for this signature. "
            "Then propose the read-only checks (k8s_deployment_health, k8s_events, k8s_pod_logs) needed to confirm. "
            "Only after the evidence is in, recommend mitigation, and state explicitly which steps require approval."
        ),
    },
    "rca_draft": {
        "description": "Draft a blameless incident review from the knowledge base plus supplied timeline notes.",
        "template": (
            "Incident: {incident}\nTimeline notes: {notes}\n\n"
            "Retrieve comparable RCAs with kb_search, then draft the review with Summary, Impact, Timeline, "
            "Root cause, Contributing factors, Detection gaps and Action items. Cite every claim."
        ),
    },
    "change_review": {
        "description": "Review a Terraform change against platform standards and the policy engine's findings.",
        "template": (
            "Directory: {directory}\nWorkspace: {workspace}\n\n"
            "Run tf_fmt_check, tf_validate, tf_plan_summary and tf_policy_check. Retrieve the relevant platform "
            "standards with kb_search. Classify risk, list irreversible operations, and end with approve or block."
        ),
    },
    "mttr_review": {
        "description": "Find recurring failure signatures across RCAs and propose automation to cut MTTR.",
        "template": (
            "Window: {window}\n\n"
            "Search the RCA corpus for repeated signatures, group them, and for each group state the detection gap, "
            "the manual step that dominated recovery time, and the specific automation that would remove it."
        ),
    },
}
