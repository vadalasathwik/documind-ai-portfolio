"""Immutable server-controlled assistant definitions and workflow policy."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from fastapi import HTTPException

from ..medical.policy import MEDICAL_SAFETY_POLICY_ID
from .contracts import AssistantDomain


AssistantStatus = Literal["enabled", "preview"]


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    assistant_id: AssistantDomain
    display_name: str
    description: str
    status: AssistantStatus
    workflows: tuple[str, ...]
    execution_modes: tuple[str, ...]
    system_instruction_id: str
    allowed_tool_ids: tuple[str, ...]
    context_policy_id: str
    execution_policy_id: str
    input_capabilities: tuple[str, ...]
    output_capabilities: tuple[str, ...]
    data_domain: str
    model_requirements: tuple[str, ...]


class AgentRegistry:
    """Build-time definitions become read-only after validation."""

    def __init__(self, definitions: tuple[AgentDefinition, ...]) -> None:
        indexed: dict[str, AgentDefinition] = {}
        for definition in definitions:
            if definition.assistant_id in indexed:
                raise ValueError(f"Duplicate assistant definition: {definition.assistant_id}")
            if definition.status == "enabled" and (not definition.workflows or not definition.execution_modes):
                raise ValueError(f"Assistant {definition.assistant_id} has no supported execution path")
            if len(definition.allowed_tool_ids) != len(set(definition.allowed_tool_ids)):
                raise ValueError(f"Assistant {definition.assistant_id} has duplicate tool permissions")
            indexed[definition.assistant_id] = definition
        expected = {"general", "document", "medical", "financial"}
        if set(indexed) != expected:
            raise ValueError("The registry must define all four assistant identities")
        self._definitions = MappingProxyType(indexed)

    def resolve(self, assistant_id: str, workflow_id: str | None = None) -> AgentDefinition:
        definition = self._definitions.get(assistant_id)
        if definition is None or definition.status != "enabled":
            raise HTTPException(404, "Assistant workflow is unavailable.")
        if workflow_id is not None and workflow_id not in definition.workflows:
            raise HTTPException(422, "The requested workflow is not supported by this assistant.")
        return definition

    def authorize_tool(self, assistant_id: str, tool_id: str) -> AgentDefinition:
        definition = self.resolve(assistant_id)
        if tool_id not in definition.allowed_tool_ids:
            raise HTTPException(403, "This assistant is not permitted to use the requested capability.")
        return definition

    def validate_workflows(self, registered_workflows: tuple[str, ...]) -> None:
        registered = set(registered_workflows)
        allowed = {workflow for item in self._definitions.values() if item.status == "enabled" for workflow in item.workflows}
        if not registered.issubset(allowed):
            raise ValueError("A workflow is registered without an enabled assistant definition")
        if "general.direct" not in registered:
            raise ValueError("General Assistant requires its direct inference workflow")

    def public_capabilities(self) -> tuple[dict[str, object], ...]:
        """Return a deliberately narrow DTO; policy internals and prompts stay private."""
        return tuple({
            "id": item.assistant_id,
            "display_name": item.display_name,
            "description": item.description,
            "status": item.status,
            "execution_modes": item.execution_modes,
        } for item in self._definitions.values())


DOCUMENT_TOOLS = (
    "semantic_search", "keyword_search", "hybrid_search", "get_document_metadata",
    "get_document_section", "summarize_document", "compare_document_evidence", "validate_citations",
)


def default_agent_registry(*, medical_ingestion_enabled: bool = False, medical_chat_enabled: bool = False) -> AgentRegistry:
    medical_workflows = ("medical.extract", "medical.prescription.extract") if medical_ingestion_enabled else ("medical.preview",)
    medical_modes = ("extract", "prescription_extract") if medical_ingestion_enabled else ()
    medical_outputs = ("structured_report", "structured_prescription", "source_evidence") if medical_ingestion_enabled else ()
    if medical_chat_enabled:
        medical_workflows += ("medical.chat",)
        medical_modes += ("document_chat",)
        medical_outputs += ("grounded_answers", "citations")
    return AgentRegistry((
        AgentDefinition("general", "General Assistant", "A private local assistant for everyday questions.", "enabled",
            ("general.direct",), ("direct",), "general.local.v1", (), "general.context.v1", "general.execution.v1",
            ("text", "conversation_history"), ("text", "streaming", "usage"), "general_user_content", ("local_generation",)),
        AgentDefinition("document", "Document Assistant", "Answers grounded in documents you select.", "enabled",
            ("document.standard", "document.agentic", "document.auto"), ("standard", "agentic", "auto"),
            "document.grounded.v1", DOCUMENT_TOOLS, "document.context.v1", "document.execution.v1",
            ("text", "selected_documents", "conversation_history"), ("text", "streaming", "citations", "evidence", "usage"),
            "owner_scoped_documents", ("local_generation", "local_embeddings", "pgvector")),
        AgentDefinition("medical", "Medical Assistant",
            "Synthetic-only document review and evidence-grounded chat." if medical_chat_enabled else "Synthetic report and prescription extraction/review only." if medical_ingestion_enabled else "Preview only. Medical workflows are not available.",
            "enabled" if medical_ingestion_enabled else "preview",
            medical_workflows,
            medical_modes,
            "medical.extract.v1" if medical_ingestion_enabled else "medical.unavailable", (),
            "medical.extract.context.v1" if medical_ingestion_enabled else "preview.none", MEDICAL_SAFETY_POLICY_ID,
            (), medical_outputs,
            "owner_scoped_medical_records" if medical_ingestion_enabled else "medical_domain_unavailable",
            ("local_generation",) if medical_ingestion_enabled else ()),
        AgentDefinition("financial", "Financial Assistant", "Preview only. Financial workflows are not available.", "preview",
            ("financial.preview",), (), "financial.unavailable", (), "preview.none", "preview.none", (), (),
            "financial_domain_unavailable", ()),
    ))
