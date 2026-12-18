from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Assistant = Literal["general", "document"]


class ConversationWrite(BaseModel):
    assistant: Assistant
    conversation: dict[str, Any]
    preferences: dict[str, Any] = Field(default_factory=dict)
    selected_document_ids: list[str] = Field(default_factory=list, max_length=500)
    draft: str = Field(default="", max_length=12000)
    status: Literal["pending", "streaming", "completed", "stopped", "interrupted", "failed"] = "completed"
    idempotency_key: str | None = Field(default=None, max_length=128)

    @field_validator("selected_document_ids")
    @classmethod
    def unique_sources(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("Selected document IDs must be unique")
        return value

    @field_validator("conversation")
    @classmethod
    def validate_conversation(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(str(value).encode("utf-8")) > 8_000_000:
            raise ValueError("Conversation exceeds the allowed size")
        if not isinstance(value.get("id"), str) or not isinstance(value.get("nodes"), dict):
            raise ValueError("Conversation tree is invalid")
        nodes = value["nodes"]
        roots = value.get("rootMessageIds")
        if not isinstance(roots, list) or any(root not in nodes for root in roots):
            raise ValueError("Conversation roots are invalid")
        if value.get("selectedRootId") is not None and value.get("selectedRootId") not in roots:
            raise ValueError("Selected conversation root is invalid")
        if len(nodes) > 1000:
            raise ValueError("Conversation contains too many messages")
        node_ids = set(nodes)
        for key, node in nodes.items():
            if not isinstance(node, dict) or node.get("id") != key or node.get("conversationId") != value["id"] or node.get("role") not in {"user", "assistant"} or not isinstance(node.get("content"), str) or len(node["content"]) > 12000:
                raise ValueError("Conversation message is invalid")
            if node.get("parentId") is not None and node.get("parentId") not in node_ids:
                raise ValueError("Conversation branch references a missing parent")
            children = node.get("childIds")
            if not isinstance(children, list) or any(child not in node_ids or nodes[child].get("parentId") != key for child in children):
                raise ValueError("Conversation branch references an invalid child")
            if node.get("selectedChildId") is not None and node.get("selectedChildId") not in children:
                raise ValueError("Selected conversation branch is invalid")
        return value


class ConversationList(BaseModel):
    items: list[dict[str, Any]]
    total: int
    offset: int
    limit: int


class UsageWrite(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    strategy: str = Field(min_length=1, max_length=32)
    duration_ms: int | None = Field(default=None, ge=0)
    time_to_first_token_ms: int | None = Field(default=None, ge=0)
    actual_input_tokens: int | None = Field(default=None, ge=0)
    actual_output_tokens: int | None = Field(default=None, ge=0)
    estimated_input_tokens: int | None = Field(default=None, ge=0)
    model_calls: int | None = Field(default=None, ge=0)
    tool_calls: int | None = Field(default=None, ge=0)
    completion_status: str = Field(default="completed", max_length=24)
