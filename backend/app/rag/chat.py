"""Grounded answer orchestration with citation-ID validation."""

import re
import time
from contextlib import aclosing
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any, Callable

from ..chat import ChatService, StreamTrace
from ..config import Settings
from ..schemas import ChatMessage
from .context import RagContextBuilder
from .errors import RagError
from .retrieval import RetrievalService
from .schemas import Citation, EvidenceResult, PlaygroundResponse, RagAnswer, RetrievalTelemetry, RetrievalStrategy

CITATION_PATTERN = re.compile(r"\[(S[1-9][0-9]*)\]")
_QUERY_STOP_WORDS = frozenset({"a", "an", "and", "are", "as", "at", "be", "by", "does", "for", "from", "give", "how", "i", "in", "is", "it", "me", "of", "on", "or", "please", "say", "show", "tell", "that", "the", "their", "this", "to", "use", "was", "what", "when", "where", "which", "who", "with"})
INSUFFICIENT_ANSWER = "The selected documents did not provide enough evidence to answer that question. Try narrowing the question or selecting other indexed documents."
INVALID_CITATION_ANSWER = "I couldn't validate the answer's citations against the evidence included in the prompt, so I can't present it as grounded. Try again or inspect the retrieved passages."


def _lexical_terms(text: str) -> set[str]:
    terms = re.findall(r"[\w-]+", text.casefold())
    normalized = {
        term[:-1] if term.endswith("s") and len(term) > 4 and not term.endswith("ss") else term
        for term in terms if len(term) > 1 and term not in _QUERY_STOP_WORDS
    }
    if {"above", "below", "within", "outside"} & normalized:
        normalized.add("range")
    if re.search(r"reference\s+(?:interval|range)", text, re.IGNORECASE):
        normalized.add("range")
    return normalized


def evidence_is_sufficient(question: str, evidence: list[EvidenceResult], semantic_threshold: float = 0.65,
                            *, context_questions: list[str] | None = None,
                            lexical_threshold: float = 0.5,
                            allow_zero_keyword_lexical: bool = False) -> bool:
    """Require a strong semantic match or meaningful exact-term support.

    A non-empty top-k result is not itself evidence of relevance. The lexical
    fallback preserves exact keyword/identifier searches without treating a
    single generic word as support for an unrelated answer.
    """
    if any(item.semantic_similarity is not None and item.semantic_similarity >= semantic_threshold for item in evidence):
        return True
    query_terms = [_lexical_terms(question)]
    if context_questions:
        query_terms.extend(_lexical_terms(item) for item in context_questions[-2:])
    query_terms = [terms for terms in query_terms if terms]
    for item in evidence:
        # Agentic RAG keeps its prior requirement that lexical matches also
        # have a positive retrieval keyword score. Medical follow-ups opt in
        # because their current wording may differ from the retrieved turn.
        if not allow_zero_keyword_lexical and (not item.keyword_score or item.keyword_score <= 0):
            continue
        content = _lexical_terms(item.content)
        for terms in query_terms:
            matched = terms & content
            if len(terms) >= 2 and len(matched) >= 2 and len(matched) / len(terms) >= lexical_threshold:
                return True
            if len(terms) == 1 and (len(next(iter(terms))) >= 9 or re.search(r"\d", next(iter(terms)))) and matched:
                return True
    return False


@dataclass
class PreparedRag:
    question: str
    messages: list[dict[str, str]]
    evidence: list[EvidenceResult]
    retrieval: PlaygroundResponse
    telemetry: RetrievalTelemetry
    insufficient_evidence: bool
    started_at: float
    insufficient_answer: str = INSUFFICIENT_ANSWER


class RagChatService:
    def __init__(self, settings: Settings, retrieval: RetrievalService, context: RagContextBuilder, chat: ChatService) -> None:
        self.settings, self.retrieval, self.context, self.chat = settings, retrieval, context, chat

    async def prepare(self, question: str, history: list[ChatMessage], document_ids: list[str], strategy: RetrievalStrategy,
                      top_k: int, *, system_addendum: str = "", context_questions: list[str] | None = None,
                      lexical_threshold: float = 0.5,
                      allow_zero_keyword_lexical: bool = False,
                      insufficient_answer: str | None = None,
                      retrieval_question: str | None = None,
                      evidence_priority: Callable[[EvidenceResult], Any] | None = None) -> PreparedRag:
        started = time.perf_counter()
        result = await self.retrieval.retrieve(retrieval_question or question, document_ids, strategy, top_k)
        self.retrieval.attach_filenames(result)
        all_results = [EvidenceResult.model_validate(item) for item in result["results"]]
        all_candidates = [EvidenceResult.model_validate(item) for item in result["candidates"]]
        if evidence_priority is not None:
            all_results.sort(key=evidence_priority, reverse=True)
        built = self.context.build(question, history, all_results, system_addendum=system_addendum)
        included = built["sources"]
        result_by_chunk = {item.chunk_id: item for item in all_results}
        for item in all_candidates:
            selected = result_by_chunk.get(item.chunk_id)
            if selected is None:
                item.included_in_context = False
                item.exclusion_reason = "not_selected_top_k"
            else:
                item.included_in_context = selected.included_in_context
                item.exclusion_reason = selected.exclusion_reason
        for item in result["results"]:
            typed = result_by_chunk[item["chunk_id"]]
            item.update(typed.model_dump())
        telemetry = RetrievalTelemetry(
            strategy=strategy,
            query_embedding_duration_ms=result["query_embedding_duration_ms"],
            database_retrieval_duration_ms=result["database_retrieval_duration_ms"],
            candidate_chunk_count=result["candidate_count"],
            selected_chunk_count=len(included),
            context_assembly_duration_ms=built["context_assembly_duration_ms"],
            estimated_context_tokens=built["estimated_context_tokens"],
            estimated_system_tokens=built["estimated_system_tokens"],
            estimated_history_tokens=built["estimated_history_tokens"],
            estimated_evidence_tokens=built["estimated_evidence_tokens"],
            estimated_user_input_tokens=built["estimated_user_input_tokens"],
            estimated_tool_context_tokens=built["estimated_tool_context_tokens"],
        )
        retrieval_response = PlaygroundResponse(
            query=question, document_ids=result["document_ids"], strategy=strategy,
            results=[EvidenceResult.model_validate(item) for item in result["results"]],
            candidates=all_candidates, telemetry=telemetry,
        )
        return PreparedRag(question, built["messages"], included, retrieval_response, telemetry,
            not evidence_is_sufficient(question, included, context_questions=context_questions,
                                       lexical_threshold=lexical_threshold,
                                       allow_zero_keyword_lexical=allow_zero_keyword_lexical), started,
            insufficient_answer or INSUFFICIENT_ANSWER)

    async def complete(self, prepared: PreparedRag) -> RagAnswer:
        if prepared.insufficient_evidence:
            return self._answer(prepared, prepared.insufficient_answer, None, None, None, None, time.perf_counter())
        text, response, duration = await self.chat.complete_custom(prepared.messages)
        return self._answer(
            prepared, text, response.get("eval_count"), response.get("prompt_eval_count"),
            response.get("eval_duration"), None, time.perf_counter(), duration, None, response.get("load_duration"), response.get("prompt_eval_duration"),
        )

    async def stream(self, prepared: PreparedRag) -> AsyncGenerator[tuple[str, Any], None]:
        if prepared.insufficient_evidence:
            yield prepared.insufficient_answer, self._answer(prepared, prepared.insufficient_answer, None, None, None, None, time.perf_counter())
            return
        trace = StreamTrace()
        assembled = ""
        async with aclosing(self.chat.stream_custom(prepared.messages, trace)) as provider_stream:
            async for delta, chunk in provider_stream:
                if delta:
                    assembled += delta
                    yield delta, None
        response = trace.final_response
        answer = self._answer(prepared, assembled, response.get("eval_count"), response.get("prompt_eval_count"), response.get("eval_duration"), trace.first_token_ms, time.perf_counter(), trace.inference_duration_ms, trace.queue_wait_duration_ms, response.get("load_duration"), response.get("prompt_eval_duration"))
        yield "", answer

    def _answer(self, prepared: PreparedRag, raw: str, generated: Any, prompt: Any, eval_duration_ns: Any, ttft: int | None, finished: float, inference_ms: int | None = None, queue_wait_ms: int | None = None, load_duration_ns: Any = None, prompt_eval_duration_ns: Any = None) -> RagAnswer:
        allowed = {item.citation_id: item for item in prepared.evidence}
        cited = list(dict.fromkeys(CITATION_PATTERN.findall(raw)))
        valid = bool(cited) and all(identifier in allowed for identifier in cited)
        if prepared.insufficient_evidence:
            valid = True
            answer_text = prepared.insufficient_answer
            cited = []
        elif not valid:
            answer_text = INVALID_CITATION_ANSWER
            cited = []
        else:
            answer_text = raw
        citations = [Citation(
            citation_id=identifier,
            chunk_id=allowed[identifier].chunk_id,
            document_id=allowed[identifier].document_id,
            filename=allowed[identifier].filename,
            page_number=allowed[identifier].page_number,
            section_heading=allowed[identifier].section_heading,
            source_label=allowed[identifier].source_label,
        ) for identifier in cited]
        speed = None
        if isinstance(generated, int) and isinstance(eval_duration_ns, int) and eval_duration_ns > 0:
            speed = round(generated / (eval_duration_ns / 1_000_000_000), 2)
        total_ms = round((finished - prepared.started_at) * 1000)
        telemetry = prepared.telemetry.model_copy(update={
            "prompt_tokens": prompt if isinstance(prompt, int) else None,
            "generated_tokens": generated if isinstance(generated, int) else None,
            "estimated_input_tokens": prepared.telemetry.estimated_context_tokens,
            "actual_provider_input_tokens": prompt if isinstance(prompt, int) else None,
            "output_tokens": generated if isinstance(generated, int) else None,
            "reserved_output_tokens": self.settings.ollama_max_output_tokens,
            "retrieved_evidence_tokens": prepared.telemetry.estimated_evidence_tokens,
            "conversation_history_tokens": prepared.telemetry.estimated_history_tokens,
            "cumulative_model_call_tokens": (prompt + generated) if isinstance(prompt, int) and isinstance(generated, int) else None,
            "workflow_reported_prompt_tokens": prompt if isinstance(prompt, int) else None,
            "workflow_reported_generated_tokens": generated if isinstance(generated, int) else None,
            "workflow_token_counts_complete": isinstance(prompt, int) and isinstance(generated, int),
            "time_to_first_token_ms": ttft,
            "tokens_per_second": speed,
            "total_request_duration_ms": total_ms,
            "queue_wait_duration_ms": queue_wait_ms,
            "model_load_duration_ms": round(load_duration_ns / 1_000_000) if isinstance(load_duration_ns, int) and load_duration_ns >= 0 else None,
            "prompt_evaluation_duration_ms": round(prompt_eval_duration_ns / 1_000_000) if isinstance(prompt_eval_duration_ns, int) and prompt_eval_duration_ns >= 0 else None,
            "answer_generation_duration_ms": round(eval_duration_ns / 1_000_000) if isinstance(eval_duration_ns, int) and eval_duration_ns >= 0 else None,
        })
        retrieval_response = prepared.retrieval.model_copy(update={"telemetry": telemetry})
        return RagAnswer(answer=answer_text, citations=citations, insufficient_evidence=prepared.insufficient_evidence, citation_ids_validated=valid, retrieval=retrieval_response, telemetry=telemetry)
