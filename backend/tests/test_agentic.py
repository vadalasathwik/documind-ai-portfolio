"""Fast, synthetic-only checks for the bounded Agentic RAG graph."""

import asyncio
import time
import pytest

from app.rag.agentic import (
    MAX_DEADLINE_SECONDS,
    MAX_GRAPH_STEPS,
    MAX_OUTPUT_TOKENS,
    MAX_REFORMULATIONS,
    MAX_TOOL_CALLS,
    ApprovedToolRegistry,
    AgenticRagService,
    classify_intent,
    evidence_is_sufficient,
)
from app.rag.schemas import EvidenceResult
from app.rag.errors import RagError
from runtime_test_helpers import make_test_settings
from app.rag.database import current_owner_id
from app.agent_runtime.contracts import ExecutionBudget, ExecutionContext, ModelConfiguration, UsageAccounting
from app.agent_runtime.runtime import current_execution_context


class FakeDocuments:
    def get_document(self, owner_id, document_id):
        return type("Document", (), {"original_filename": "Synthetic policy.txt", "processing_status": "ready", "size_bytes": 123, "page_count": 1})()


class FakeRetrieval:
    documents = FakeDocuments()

    def validate_scope(self, document_ids):
        if not document_ids or any(value not in {"synthetic-a", "synthetic-b"} for value in document_ids):
            raise RagError("document_scope_violation", "scope denied", 403)


def make_service():
    return AgenticRagService(make_test_settings(), FakeRetrieval(), object(), object())


def make_tool_context(scope=("synthetic-a",)):
    return ExecutionContext(
        request_id="synthetic-tool-test", owner_id="synthetic-owner", assistant_domain="document", workflow_id="document.agentic",
        conversation_id=None, active_branch_id=None, response_message_id=None,
        authorized_source_scope=tuple(scope), runtime_identity="synthetic-runtime",
        model=ModelConfiguration("qwen3.5:9b", "nomic-embed-text:latest", 4096, 512, False),
        budget=ExecutionBudget(time.monotonic() + 5, 4096, 3584, 512, 8, 8, 8, 1000),
        cancellation=asyncio.Event(), usage=UsageAccounting(), events=asyncio.Queue(), session_token="synthetic-session",
    )


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Compare the policies", "comparison"),
        ("What are the differences between the plans?", "comparison"),
        ("Find conflicts in these rules", "comparison"),
        ("Summarize the policy", "summary"),
        ("Give me an overview", "summary"),
        ("List the key points", "summary"),
        ("Extract the approval fields as JSON", "extraction"),
        ("Return a structured table of dates", "extraction"),
        ("List all requirements", "extraction"),
        ("When does the policy renew?", "question"),
    ],
)
def test_intent_classification(question, expected):
    assert classify_intent(question) == expected


def test_graph_has_bounded_workflow_nodes_and_no_persistence():
    service = make_service()
    nodes = set(service.graph.get_graph().nodes)
    assert {"validate", "classify", "route", "plan", "retrieve", "assess", "reformulate", "execute_tools", "generate", "verify", "claim_support", "finalize", "insufficient", "handle_error"} <= nodes
    assert service.graph.checkpointer is None
    assert MAX_REFORMULATIONS == 2
    assert MAX_TOOL_CALLS == 8
    assert MAX_GRAPH_STEPS == 16
    assert MAX_DEADLINE_SECONDS == 180
    assert MAX_OUTPUT_TOKENS == 1024


@pytest.mark.asyncio
async def test_tool_registry_rejects_unregistered_callable_names():
    registry = ApprovedToolRegistry(FakeRetrieval(), session_is_valid=lambda _context: True)
    with pytest.raises(RagError, match="not available"):
        await registry.execute("run_shell", {"command": "whoami"}, ["synthetic-a"])


@pytest.mark.asyncio
async def test_tool_registry_rejects_documents_outside_explicit_scope():
    registry = ApprovedToolRegistry(FakeRetrieval(), session_is_valid=lambda _context: True)
    token = current_execution_context.set(make_tool_context())
    try:
        with pytest.raises(RagError, match="outside the current selection"):
            await registry.execute("get_document_metadata", {"document_ids": ["synthetic-private"]}, ["synthetic-a"])
    finally:
        current_execution_context.reset(token)


@pytest.mark.asyncio
async def test_tool_registry_metadata_is_local_and_scoped():
    registry = ApprovedToolRegistry(FakeRetrieval(), session_is_valid=lambda _context: True)
    context_token = current_execution_context.set(make_tool_context())
    owner_token = current_owner_id.set("synthetic-owner")
    try:
        result = await registry.execute("get_document_metadata", {"document_ids": ["synthetic-a"]}, ["synthetic-a"])
    finally:
        current_owner_id.reset(owner_token)
        current_execution_context.reset(context_token)
    assert result["documents"][0]["filename"] == "Synthetic policy.txt"


@pytest.mark.asyncio
async def test_citation_tool_requires_known_scoped_ids():
    registry = ApprovedToolRegistry(FakeRetrieval(), session_is_valid=lambda _context: True)
    token = current_execution_context.set(make_tool_context())
    from app.agent_runtime.tool_registry import current_authorized_citation_ids
    citation_token = current_authorized_citation_ids.set(("S1",))
    try:
        valid = await registry.execute("validate_citations", {"citation_ids": ["S1"]}, ["synthetic-a"])
        invalid = await registry.execute("validate_citations", {"citation_ids": ["S99"], "allowed_citation_ids": ["S99"]}, ["synthetic-a"])
    finally:
        current_authorized_citation_ids.reset(citation_token)
        current_execution_context.reset(token)
    assert valid["valid"] is True
    assert invalid["valid"] is False


@pytest.mark.asyncio
async def test_citation_tool_ignores_caller_allowlist_without_server_evidence():
    registry = ApprovedToolRegistry(FakeRetrieval(), session_is_valid=lambda _context: True)
    token = current_execution_context.set(make_tool_context())
    try:
        with pytest.raises(RagError, match="server-included evidence"):
            await registry.execute("validate_citations", {
                "citation_ids": ["S99"], "allowed_citation_ids": ["S99"],
            }, ["synthetic-a"])
    finally:
        current_execution_context.reset(token)


def test_evidence_router_never_loops_after_retry_budget():
    service = make_service()
    state = {"evidence_sufficient": False, "reformulations": ["a", "b"], "metrics": {"tool_calls": 2}}
    assert service._after_assess(state) == "insufficient"


def test_evidence_router_routes_supported_comparison_to_tools():
    service = make_service()
    state = {"evidence_sufficient": True, "intent": "comparison", "selected_document_ids": ["synthetic-a", "synthetic-b"],
             "passages": [], "reformulations": [], "metrics": {"tool_calls": 0}}
    assert service._after_assess(state) == "tools"


@pytest.mark.asyncio
async def test_agentic_workflow_does_not_repeat_a_seeded_initial_retrieval():
    service = make_service()
    state = {"seeded_retrieval": True, "passages": [], "metrics": {"graph_steps": 3, "tool_calls": 0}}
    result = await service._retrieve(state)
    assert result["metrics"]["tool_calls"] == 0
    assert result["metrics"]["graph_steps"] == 4


def test_evidence_gate_rejects_weak_semantic_matches_for_no_answer_queries():
    weak = [EvidenceResult(citation_id="S1", chunk_id="a" * 32, document_id="b" * 32,
        filename="Synthetic guide.txt", source_label="Section 1", content="Employees use the sample office.",
        semantic_similarity=0.61)]
    assert evidence_is_sufficient("What is the employee home address?", weak) is False
    assert evidence_is_sufficient("What is the limit?", weak) is False


def test_evidence_gate_accepts_strong_semantic_and_meaningful_keyword_matches():
    strong = [EvidenceResult(citation_id="S1", chunk_id="a" * 32, document_id="b" * 32,
        filename="Synthetic policy.txt", source_label="Section 1", content="Records are retained for five years.",
        semantic_similarity=0.68)]
    exact = [EvidenceResult(citation_id="S1", chunk_id="c" * 32, document_id="d" * 32,
        filename="Synthetic policy.txt", source_label="Section 1", content="The renewal period is 90 days.",
        keyword_score=0.25)]
    assert evidence_is_sufficient("What is the retention period?", strong) is True
    assert evidence_is_sufficient("What is the renewal period?", exact) is True
