from app.rag.chat import INSUFFICIENT_ANSWER, PreparedRag, RagChatService
from app.rag.routing import RouteDecision, choose_adaptive_route, with_route_telemetry
from app.rag.schemas import EvidenceResult, PlaygroundResponse, RetrievalTelemetry
from runtime_test_helpers import make_test_settings


def make_prepared(document_ids: list[str], evidence_ids: list[str], *, insufficient: bool = False,
                  estimated_tokens: int = 400) -> PreparedRag:
    passages = [EvidenceResult(citation_id=f"S{index}", chunk_id=f"{index:032x}", document_id=document_id,
        filename=f"synthetic-{index}.pdf", source_label="Page 1", content="Synthetic invented policy evidence.",
        semantic_similarity=0.72, included_in_context=True) for index, document_id in enumerate(evidence_ids, start=1)]
    telemetry = RetrievalTelemetry(strategy="hybrid", database_retrieval_duration_ms=5,
        candidate_chunk_count=len(passages), selected_chunk_count=len(passages), estimated_context_tokens=estimated_tokens)
    retrieval = PlaygroundResponse(query="fixture question", document_ids=document_ids, strategy="hybrid",
        results=passages, candidates=passages, telemetry=telemetry)
    return PreparedRag("fixture question", [], passages, retrieval, telemetry, insufficient, 1.0)


def test_auto_routes_supported_straightforward_question_to_quick_path():
    result = choose_adaptive_route("When is access reviewed?", ["a"], make_prepared(["a"], ["a"]),
        context_limit=4096, reserved_output_tokens=1024, time_budget_seconds=120)
    assert result.strategy == "standard"
    assert result.reason == "straightforward_supported_question"


def test_unrelated_selected_documents_do_not_force_deep_analysis_for_a_direct_answer():
    selected = [f"doc-{index}" for index in range(10)]
    result = choose_adaptive_route("When is access reviewed?", selected, make_prepared(selected, [selected[0]]),
        context_limit=4096, reserved_output_tokens=1024, time_budget_seconds=120)
    assert result.strategy == "standard"
    assert result.evidence_coverage == 0.1


def test_auto_routes_explicit_multidocument_comparison_to_deep_path():
    result = choose_adaptive_route("Compare the two approval policies.", ["a", "b"], make_prepared(["a", "b"], ["a"]),
        context_limit=4096, reserved_output_tokens=1024, time_budget_seconds=120)
    assert result.strategy == "agentic"
    assert result.reason == "multi_document_comparison"
    assert result.evidence_coverage == 0.5


def test_auto_escalates_weak_nonempty_first_retrieval_but_not_empty_results():
    weak = make_prepared(["a"], ["a"], insufficient=True)
    empty = make_prepared(["a"], [], insufficient=True)
    assert choose_adaptive_route("What is CEDAR-17?", ["a"], weak, context_limit=4096,
        reserved_output_tokens=1024, time_budget_seconds=120).reason == "initial_retrieval_needs_investigation"
    assert choose_adaptive_route("What is the missing address?", ["a"], empty, context_limit=4096,
        reserved_output_tokens=1024, time_budget_seconds=120).reason == "no_initial_evidence_abstain"


def test_context_and_time_budgets_bound_escalation():
    evidence = make_prepared(["a", "b"], ["a"], estimated_tokens=2400)
    context_limited = choose_adaptive_route("Compare the two rules.", ["a", "b"], evidence,
        context_limit=4096, reserved_output_tokens=1024, time_budget_seconds=120)
    time_limited = choose_adaptive_route("Compare the two rules.", ["a", "b"], make_prepared(["a", "b"], ["a"]),
        context_limit=4096, reserved_output_tokens=1024, time_budget_seconds=30)
    assert context_limited.reason == "context_budget_favors_single_pass"
    assert time_limited.reason == "time_budget_favors_single_pass"


def test_manual_route_omits_unmeasured_initial_evidence_coverage():
    prepared = make_prepared(["a"], [], insufficient=True)
    answer = RagChatService(make_test_settings(), None, None, None)._answer(
        prepared, INSUFFICIENT_ANSWER, None, None, None, None, 2.0)  # type: ignore[arg-type]
    result = with_route_telemetry(answer, RouteDecision("standard", "manual_override_quick_answer", "low", None), "standard", 1024)
    assert result.telemetry.evidence_coverage is None
