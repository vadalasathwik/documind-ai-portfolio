"""Public API schemas; provider payloads are intentionally not exposed directly."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=12_000)

    @field_validator("content")
    @classmethod
    def content_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message cannot be blank")
        return value


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1, max_length=40)
    stream: bool = True
    conversation_id: str | None = Field(default=None, max_length=128)
    active_branch_id: str | None = Field(default=None, max_length=128)
    response_message_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def last_message_must_be_user(self) -> "ChatRequest":
        if self.messages[-1].role != "user":
            raise ValueError("The latest conversation message must be from the user")
        return self


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class HealthResponse(BaseModel):
    status: Literal["ok"]
    backend_available: bool
    ollama_available: bool
    configured_model: str
    model_available: bool
    version: str
    context_length: int
    max_output_tokens: int
    context_safety_margin_percent: int = 8
    system_prompt_estimated_tokens: int


class RuntimeIdentityResponse(BaseModel):
    environment: Literal["personal", "development", "testing"]
    isolated: bool
    rag_enabled: bool
    runtime_id: str


class ModelInfo(BaseModel):
    name: str
    approved: bool
    capabilities: list[str]


class ModelsResponse(BaseModel):
    ollama_available: bool
    configured_model: str
    models: list[ModelInfo]


class InferenceMetrics(BaseModel):
    backend_inference_duration_ms: int | None = None
    end_to_end_request_duration_ms: int | None = None
    time_to_first_token_ms: int | None = None
    client_time_to_first_token_ms: int | None = None
    model_load_duration_ms: int | None = None
    generated_tokens: int | None = None
    prompt_tokens: int | None = None
    tokens_per_second: float | None = None
    queue_wait_duration_ms: int | None = None


class ChatResponse(BaseModel):
    message: ChatMessage
    metrics: InferenceMetrics
