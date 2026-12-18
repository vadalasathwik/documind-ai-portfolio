"""Deterministic, evidence-aware routing for automatic document answers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .chat import PreparedRag
from .schemas import RagAnswer

AnswerMode = Literal["auto", "standard", "agentic"]
ExecutionStrategy = Literal["standard", "agentic"]


@dataclass(frozen=True)
class RouteDecision:
    strategy: ExecutionStrategy
    reason: str
    complexity: str
    evidence_coverage: float | None


_COMPARISON = re.compile(r"\b(compare|comparison|versus|vs\.?|difference|differences|conflict|reconcile)\b", re.I)
_BROAD = re.compile(r"\b(all|every|across|between|comprehensive|in depth|deep dive|multi[- ]step|together|synthesi[sz]e)\b", re.I)
_ROUTING_STOP = {"what", "when", "where", "which", "who", "is", "are", "the", "a", "an", "in", "of", "to", "for", "does", "do", "how", "and", "or", "me", "my", "tell", "please", "selected", "document", "documents", "policy"}


def choose_adaptive_route(
    question: str,
    selected_document_ids: list[str],
    initial: PreparedRag,
    *,
    context_limit: int,
    reserved_output_tokens: int,
    time_budget_seconds: int,
) -> RouteDecision:
    """Route only from request shape and first-pass retrieval metadata.

    This deliberately uses no model call for classification. The initial selected
    source scope is immutable; all coverage calculations are intersections with it.
    """
    from .agentic import classify_intent

    selected = set(selected_document_ids)
    evidence = [item for item in initial.retrieval.results if item.document_id in selected]
    covered = {item.document_id for item in evidence}
    coverage = len(covered) / max(1, len(selected))
    intent = classify_intent(question)
    prompt_budget = max(1, context_limit - reserved_output_tokens)
    estimated = initial.telemetry.estimated_context_tokens or 0
    near_budget = estimated >= int(prompt_budget * 0.78)

    if near_budget:
        return RouteDecision("standard", "context_budget_favors_single_pass", "high", coverage)
    if time_budget_seconds < 45:
        return RouteDecision("standard", "time_budget_favors_single_pass", "high", coverage)

    if _COMPARISON.search(question) and len(selected) > 1:
        return RouteDecision("agentic", "multi_document_comparison", "high", coverage)
    if intent in {"summary", "extraction"} and (len(selected) > 1 or _BROAD.search(question)):
        return RouteDecision("agentic", f"broad_{intent}_coverage", "high", coverage)
    if _BROAD.search(question) and len(selected) > 1:
        return RouteDecision("agentic", "broad_multi_document_question", "high", coverage)

    if not initial.insufficient_evidence:
        return RouteDecision("standard", "straightforward_supported_question", "low", coverage)

    # Do not spend additional calls when the first search returned nothing at all.
    # A non-empty but weak first pass can benefit from bounded Agentic reformulation.
    meaningful_terms = {term.casefold() for term in re.findall(r"[\w-]+", question) if term.casefold() not in _ROUTING_STOP}
    borderline_quality = any(
        (item.semantic_similarity is not None and item.semantic_similarity >= 0.52)
        or (item.keyword_score is not None and item.keyword_score > 0 and any(char.isdigit() for char in question))
        for item in evidence
    )
    has_identifier = any(char.isdigit() for char in question)
    if evidence and (len(meaningful_terms) > 2 or has_identifier) and borderline_quality:
        return RouteDecision("agentic", "initial_retrieval_needs_investigation", "medium", coverage)
    return RouteDecision("standard", "no_initial_evidence_abstain", "low", coverage)


def with_route_telemetry(answer: RagAnswer, decision: RouteDecision, requested_mode: AnswerMode,
                         reserved_output_tokens: int, routing_duration_ms: int | None = None) -> RagAnswer:
    telemetry = answer.telemetry.model_copy(update={
        "requested_mode": requested_mode,
        "routing_reason": decision.reason,
        "routing_complexity": decision.complexity,
        "evidence_coverage": round(decision.evidence_coverage, 3) if decision.evidence_coverage is not None else None,
        "reserved_output_tokens": reserved_output_tokens,
        "routing_duration_ms": routing_duration_ms,
    })
    return answer.model_copy(update={"telemetry": telemetry,
        "retrieval": answer.retrieval.model_copy(update={"telemetry": telemetry})})
