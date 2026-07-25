"""RAG pipeline and agent orchestrator."""

from copilot.agent.orchestrator import Orchestrator
from copilot.guardrails.audit import AuditLog
from copilot.guardrails.policy import PolicyEngine
from copilot.guardrails.redaction import Redactor
from copilot.llm.ollama_client import UnavailableLLM
from copilot.rag.pipeline import RagPipeline


def test_rag_extractive_answer_with_citations(settings, retriever, tmp_path):
    audit = AuditLog(path=tmp_path / "audit.jsonl", settings=settings)
    pipeline = RagPipeline(
        settings=settings,
        retriever=retriever,
        llm=UnavailableLLM(),
        redactor=Redactor(),
        audit=audit,
    )
    answer, retrieval = pipeline.answer("how do I mitigate payments-api OOMKilled CrashLoopBackOff")
    assert retrieval.results
    assert answer.confidence > 0
    assert answer.generator == "extractive"
    assert answer.citations
    assert "[" in answer.answer  # citation markers present


def test_rag_abstains_on_irrelevant(settings, retriever, tmp_path):
    settings.data.setdefault("agent", {})["min_answer_confidence"] = 0.5
    pipeline = RagPipeline(
        settings=settings,
        retriever=retriever,
        llm=UnavailableLLM(),
        redactor=Redactor(),
        audit=AuditLog(path=tmp_path / "a.jsonl", settings=settings),
    )
    answer, _ = pipeline.answer("how do I bake sourdough bread at high altitude")
    assert answer.generator == "abstain"
    assert answer.grounded is False


def test_orchestrator_incident_triage(settings, retriever, tmp_path):
    audit = AuditLog(path=tmp_path / "audit.jsonl", settings=settings)
    rag = RagPipeline(
        settings=settings,
        retriever=retriever,
        llm=UnavailableLLM(),
        redactor=Redactor(),
        audit=audit,
    )
    orch = Orchestrator(
        settings=settings,
        rag=rag,
        policy=PolicyEngine(mode="read_only"),
        audit=audit,
        session_id="test",
    )
    run = orch.run("ALERT: payments-api in payments namespace CrashLoopBackOff OOMKilled exit 137")
    assert run.intent == "incident_triage"
    assert run.entities.get("namespace") == "payments"
    assert run.entities.get("workload") == "payments-api"
    assert run.evidence, "expected simulated read-only evidence"
    assert any(e.tool == "k8s_deployment_health" for e in run.evidence)
    # Mutating actions are proposed, not executed.
    assert run.proposed_actions
    assert all(not a.allowed_now for a in run.proposed_actions)  # read_only mode blocks them
    assert any(a.tool == "cicd_rollback_release" for a in run.proposed_actions)


def test_orchestrator_change_review_intent(settings, retriever, tmp_path):
    audit = AuditLog(path=tmp_path / "audit.jsonl", settings=settings)
    rag = RagPipeline(
        settings=settings, retriever=retriever, llm=UnavailableLLM(), redactor=Redactor(), audit=audit
    )
    orch = Orchestrator(settings=settings, rag=rag, policy=PolicyEngine(mode="read_only"), audit=audit)
    run = orch.run("review this terraform plan for the payments security group change")
    assert run.intent == "change_review"
    assert any(e.tool == "tf_policy_check" for e in run.evidence)
