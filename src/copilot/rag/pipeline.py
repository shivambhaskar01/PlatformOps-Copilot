"""RAG pipeline: retrieve -> ground -> generate -> validate citations.

Three properties matter more than answer fluency for an on-call tool:

1. **Abstention.** Below a confidence floor the pipeline refuses and names the
   missing runbook instead of improvising a procedure.
2. **Citation integrity.** Generated ``[n]`` markers are checked against the
   context that was actually supplied; hallucinated indices are stripped and the
   answer is flagged ungrounded.
3. **Determinism when the model is absent.** With no LLM reachable the
   extractive generator assembles the answer from retrieved text verbatim. Less
   readable, still correct, and it means CI exercises the whole path.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Sequence

from copilot.config import Settings, load_settings
from copilot.guardrails.audit import AuditLog
from copilot.guardrails.redaction import Redactor
from copilot.llm.ollama_client import LLM, get_llm
from copilot.llm.prompts import (
    ANSWER_SYSTEM_PROMPT,
    RCA_SYSTEM_PROMPT,
    build_answer_prompt,
    build_rca_prompt,
)
from copilot.logging_setup import get_logger
from copilot.models import Answer, Citation, ScoredChunk
from copilot.retrieval.hybrid import HybridRetriever, Method, RetrievalResult
from copilot.retrieval.tokenizer import tokenize

_LOG = get_logger(__name__)

_CITATION = re.compile(r"\[(\d{1,2})\]")
_COMMAND_LINE = re.compile(r"^\s*(?:[-*]\s*)?(?:\d+[.)]\s*)?`?(kubectl|helm|terraform|aws|gh|argocd|curl|psql)\b")
_STEP_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+\S")
_SECTION_HINTS = {
    "checks": re.compile(r"(diagnos|check|triage|investigat|symptom|detect)", re.I),
    "mitigation": re.compile(r"(mitigat|remediat|resolution|rollback|recovery|steps|procedure|fix)", re.I),
    "verification": re.compile(r"(verif|validat|confirm|post-?check|exit criteria)", re.I),
}


@dataclass
class RagPipeline:
    """Orchestrates retrieval and grounded generation."""

    settings: Settings | None = None
    retriever: HybridRetriever | None = None
    llm: LLM | None = None
    redactor: Redactor | None = None
    audit: AuditLog | None = None

    def __post_init__(self) -> None:
        self.settings = self.settings or load_settings()
        self.retriever = self.retriever or HybridRetriever(self.settings)
        self.llm = self.llm if self.llm is not None else get_llm(self.settings)
        self.redactor = self.redactor if self.redactor is not None else Redactor()
        if self.audit is None:
            self.audit = AuditLog(settings=self.settings)

    # ------------------------------------------------------------- confidence
    def confidence(self, question: str, results: Sequence[ScoredChunk]) -> float:
        """Blend retrieval strength with lexical coverage of the question.

        Score magnitudes differ per retriever, so the retrieval component is
        squashed rather than used raw; coverage anchors the estimate to
        something comparable across backends.
        """
        if not results:
            return 0.0
        top = float(results[0].score)
        squashed = top / (1.0 + top) if top > 0 else 0.0
        q_terms = set(tokenize(question))
        if q_terms:
            joined = set(tokenize(" ".join(r.chunk.text for r in results[:3])))
            coverage = len(q_terms & joined) / len(q_terms)
        else:
            coverage = 0.0
        spread = min(len({r.chunk.doc_id for r in results[:5]}) / 3.0, 1.0)
        return round(0.45 * squashed + 0.45 * coverage + 0.10 * spread, 4)

    # -------------------------------------------------------------- extraction
    def _extractive_answer(self, question: str, results: Sequence[ScoredChunk]) -> str:
        if not results:
            return "No indexed runbook or RCA matched this question."

        def harvest(kind: str) -> list[tuple[str, int]]:
            pattern = _SECTION_HINTS[kind]
            found: list[tuple[str, int]] = []
            for idx, scored in enumerate(results, start=1):
                chunk = scored.chunk
                if not pattern.search(f"{chunk.section} {chunk.title}"):
                    continue
                for line in chunk.text.splitlines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    if _STEP_LINE.match(stripped) or _COMMAND_LINE.match(stripped):
                        found.append((stripped.lstrip("-*").strip(), idx))
            return found[:8]

        top = results[0]
        lead = " ".join(
            s.strip()
            for s in re.split(r"(?<=[.!?])\s+", re.sub(r"^#+.*$", "", top.chunk.text, flags=re.M).strip())
            if s.strip()
        ).strip()
        assessment = (lead[:400] + " …") if len(lead) > 400 else lead

        checks = harvest("checks")
        mitigation = harvest("mitigation")
        verification = harvest("verification")
        # Nothing matched the section hints: fall back to any actionable line.
        if not (checks or mitigation):
            generic: list[tuple[str, int]] = []
            for idx, scored in enumerate(results, start=1):
                for line in scored.chunk.text.splitlines():
                    stripped = line.strip()
                    if _STEP_LINE.match(stripped) or _COMMAND_LINE.match(stripped):
                        generic.append((stripped.lstrip("-*").strip(), idx))
            mitigation = generic[:8]

        lines = [
            "**Assessment**",
            f"{assessment} [1]" if assessment else "Insufficient text in the top match. [1]",
            "",
        ]
        if checks:
            lines += ["**Checks**", *[f"- {text} [{idx}]" for text, idx in checks], ""]
        if mitigation:
            lines += ["**Mitigation**", *[f"{i}. {text} [{idx}]" for i, (text, idx) in enumerate(mitigation, 1)], ""]
        if verification:
            lines += ["**Verification**", *[f"- {text} [{idx}]" for text, idx in verification], ""]
        lines += [
            "**Gaps**",
            "Assembled verbatim from the retrieved sections (no local model reachable), so ordering follows the "
            "runbook rather than this specific situation. Start Ollama for a synthesised answer.",
        ]
        return "\n".join(lines)

    # -------------------------------------------------------------- validation
    def _validate_citations(self, text: str, n_context: int) -> tuple[str, list[str], bool]:
        warnings: list[str] = []
        cited = {int(m) for m in _CITATION.findall(text)}
        invalid = {c for c in cited if c < 1 or c > n_context}
        cleaned = text
        if invalid:
            warnings.append(
                f"removed hallucinated citation markers {sorted(invalid)}: only [1]-[{n_context}] were supplied"
            )
            cleaned = _CITATION.sub(lambda m: "" if int(m.group(1)) in invalid else m.group(0), cleaned)
        grounded = bool(cited - invalid)
        if not grounded:
            warnings.append("answer contains no valid citation; treat as unverified")
        return cleaned, warnings, grounded

    # ------------------------------------------------------------------ answer
    def answer(
        self,
        question: str,
        method: Method = "hybrid_rerank",
        top_k: int | None = None,
        operational_context: str = "",
        record: bool = True,
    ) -> tuple[Answer, RetrievalResult]:
        assert self.retriever is not None and self.settings is not None
        started = time.perf_counter()
        retrieval = self.retriever.retrieve(question, method=method, top_k=top_k)
        results = retrieval.results
        confidence = self.confidence(question, results)
        floor = float(self.settings.get("agent.min_answer_confidence", 0.18))

        if not results or confidence < floor:
            gaps = self._suggest_missing(question)
            answer = Answer(
                question=question,
                answer=(
                    f"Not answerable from the indexed corpus (confidence {confidence:.2f} < {floor:.2f}).\n\n"
                    f"Closest material: {gaps or 'nothing relevant'}.\n\n"
                    "Next step: author a runbook for this signature, or widen the query with the exact error string, "
                    "service name and namespace."
                ),
                citations=[_citation(sc) for sc in results[:3]],
                confidence=confidence,
                generator="abstain",
                grounded=False,
                warnings=["below confidence floor; abstained rather than guessing a procedure"],
            )
            if record and self.audit:
                self.audit.log_answer(question, answer, retrieval.meta | {"abstained": True})
            return answer, retrieval

        max_chunks = int(self.settings.get("llm.max_context_chunks", 6))
        context = list(results[:max_chunks])
        generator = "extractive"
        body: str
        assert self.llm is not None
        if getattr(self.llm, "available", False):
            prompt = build_answer_prompt(question, context, operational_context)
            safe_prompt = self.redactor.scrub_text(prompt)[0] if self.redactor else prompt
            try:
                body = self.llm.generate(safe_prompt, system=ANSWER_SYSTEM_PROMPT)
                generator = self.llm.name
            except RuntimeError as exc:
                _LOG.warning("LLM generation failed (%s); using extractive generator", exc)
                body = self._extractive_answer(question, context)
        else:
            body = self._extractive_answer(question, context)

        body, warnings, grounded = self._validate_citations(body, len(context))
        if self.redactor:
            body = self.redactor.scrub_text(body)[0]

        answer = Answer(
            question=question,
            answer=body.strip(),
            citations=[_citation(sc) for sc in context],
            confidence=confidence,
            generator=generator,
            grounded=grounded,
            warnings=warnings,
        )
        retrieval.timings_ms["total"] = int((time.perf_counter() - started) * 1000)
        if record and self.audit:
            self.audit.log_answer(question, answer, retrieval.meta | {"timings_ms": retrieval.timings_ms})
        return answer, retrieval

    def draft_rca(self, incident_summary: str, signals: str = "", top_k: int = 8) -> tuple[Answer, RetrievalResult]:
        assert self.retriever is not None
        retrieval = self.retriever.retrieve(incident_summary, method="hybrid_rerank", top_k=top_k)
        context = retrieval.results
        confidence = self.confidence(incident_summary, context)
        assert self.llm is not None
        if getattr(self.llm, "available", False) and context:
            prompt = build_rca_prompt(incident_summary, context, signals)
            safe_prompt = self.redactor.scrub_text(prompt)[0] if self.redactor else prompt
            try:
                body = self.llm.generate(safe_prompt, system=RCA_SYSTEM_PROMPT)
                generator = self.llm.name
            except RuntimeError as exc:
                _LOG.warning("LLM generation failed (%s)", exc)
                body, generator = self._extractive_answer(incident_summary, context), "extractive"
        else:
            body, generator = self._extractive_answer(incident_summary, context), "extractive"
        body, warnings, grounded = self._validate_citations(body, len(context))
        answer = Answer(
            question=incident_summary,
            answer=body.strip(),
            citations=[_citation(sc) for sc in context],
            confidence=confidence,
            generator=generator,
            grounded=grounded,
            warnings=warnings,
        )
        if self.audit:
            self.audit.log_answer(incident_summary, answer, retrieval.meta | {"mode": "rca"})
        return answer, retrieval

    # ------------------------------------------------------------------ helper
    def _suggest_missing(self, question: str) -> str:
        assert self.retriever is not None
        weak = self.retriever.search_bm25(question, top_k=3)
        if not weak:
            return ""
        return "; ".join(f"{sc.chunk.title} ({sc.chunk.source_path})" for sc in weak)

    def stats(self) -> dict[str, Any]:
        assert self.retriever is not None
        return {
            **self.retriever.stats(),
            "llm": getattr(self.llm, "name", "unknown"),
            "llm_available": bool(getattr(self.llm, "available", False)),
            "redaction_patterns": len(self.redactor.pattern_names) if self.redactor else 0,
        }


def _citation(scored: ScoredChunk) -> Citation:
    return Citation(
        chunk_id=scored.chunk.chunk_id,
        title=scored.chunk.title,
        section=scored.chunk.section,
        source_path=scored.chunk.source_path,
        score=round(float(scored.score), 4),
    )
