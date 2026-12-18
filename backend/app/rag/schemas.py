"""Typed RAG indexing, retrieval, evidence, and telemetry contracts."""

from typing import Literal

from pydantic import BaseModel, Field

from ..schemas import ChatMessage

RetrievalStrategy = Literal["semantic", "keyword", "hybrid"]
IndexStatus = Literal["not_indexed", "queued", "indexing", "ready", "failed", "cancelled", "stale"]


class IndexState(BaseModel):
    document_id: str
    status: IndexStatus
    progress: int = Field(ge=0, le=100)
    indexed_at: str | None = None
    chunk_count: int = 0
    error_code: str | None = None
    job_id: str | None = None


class IndexRequest(BaseModel):
    force: bool = False


class RagChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=12000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=40)
    document_ids: list[str] = Field(min_length=1, max_length=20)
    strategy: RetrievalStrategy = "hybrid"
    top_k: int = Field(default=4, ge=1, le=10)
    stream: bool = True
    mode: Literal["auto", "standard", "agentic"] = "auto"
    conversation_id: str | None = Field(default=None, max_length=128)
    active_branch_id: str | None = Field(default=None, max_length=128)


class PlaygroundRequest(BaseModel):
    query: str = Field(min_length=1, max_length=512)
    document_ids: list[str] = Field(min_length=1, max_length=20)
    strategy: RetrievalStrategy = "hybrid"
    top_k: int = Field(default=4, ge=1, le=10)


class EvidenceResult(BaseModel):
    citation_id: str
    chunk_id: str
    document_id: str
    filename: str
    page_number: int | None = None
    section_heading: str | None = None
    source_label: str
    content: str
    semantic_similarity: float | None = None
    cosine_distance: float | None = None
    keyword_score: float | None = None
    semantic_rank: int | None = None
    keyword_rank: int | None = None
    hybrid_rank: int | None = None
    included_in_context: bool = False
    exclusion_reason: str | None = None


class RetrievalTelemetry(BaseModel):
    strategy: RetrievalStrategy
    query_embedding_duration_ms: int | None = None
    database_retrieval_duration_ms: int
    candidate_chunk_count: int
    selected_chunk_count: int
    context_assembly_duration_ms: int | None = None
    estimated_context_tokens: int | None = None
    estimated_system_tokens: int | None = None
    estimated_history_tokens: int | None = None
    estimated_evidence_tokens: int | None = None
    estimated_user_input_tokens: int | None = None
    estimated_tool_context_tokens: int | None = None
    prompt_tokens: int | None = None
    generated_tokens: int | None = None
    estimated_input_tokens: int | None = None
    actual_provider_input_tokens: int | None = None
    output_tokens: int | None = None
    reserved_output_tokens: int | None = None
    retrieved_evidence_tokens: int | None = None
    conversation_history_tokens: int | None = None
    cumulative_model_call_tokens: int | None = None
    requested_mode: Literal["auto", "standard", "agentic"] | None = None
    routing_reason: str | None = None
    routing_complexity: Literal["low", "medium", "high"] | None = None
    evidence_coverage: float | None = Field(default=None, ge=0, le=1)
    workflow_reported_prompt_tokens: int | None = None
    workflow_reported_generated_tokens: int | None = None
    workflow_token_counts_complete: bool | None = None
    time_to_first_token_ms: int | None = None
    tokens_per_second: float | None = None
    total_request_duration_ms: int | None = None
    queue_wait_duration_ms: int | None = None
    routing_duration_ms: int | None = None
    tool_execution_duration_ms: int | None = None
    validation_duration_ms: int | None = None
    model_load_duration_ms: int | None = None
    prompt_evaluation_duration_ms: int | None = None
    answer_generation_duration_ms: int | None = None
    execution_mode: Literal["standard", "agentic"] = "standard"
    tool_call_count: int | None = None
    reformulation_count: int | None = None
    graph_step_count: int | None = None
    model_call_count: int | None = None
    claim_support_status: str | None = None


class PlaygroundResponse(BaseModel):
    query: str
    document_ids: list[str]
    strategy: RetrievalStrategy
    results: list[EvidenceResult]
    candidates: list[EvidenceResult] = Field(default_factory=list)
    telemetry: RetrievalTelemetry
    score_note: str = "Scores rank retrieval results; they are not calibrated answer-confidence probabilities."


class Citation(BaseModel):
    citation_id: str
    chunk_id: str
    document_id: str
    filename: str
    page_number: int | None = None
    section_heading: str | None = None
    source_label: str


class RagAnswer(BaseModel):
    answer: str
    citations: list[Citation]
    insufficient_evidence: bool
    citation_ids_validated: bool
    claim_support_semantically_verified: Literal[False] = False
    retrieval: PlaygroundResponse
    telemetry: RetrievalTelemetry


class RagSearchStatus(BaseModel):
    document_ids: list[str]
    statuses: list[IndexState]
