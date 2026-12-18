"""Local-only conversation management API."""

from typing import Any, Literal
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .schemas import ConversationWrite, UsageWrite

router = APIRouter(prefix="/api/conversations", tags=["conversations"])
logger = logging.getLogger("documind.conversations")


class ImportRequest(BaseModel):
    import_key: str = Field(min_length=8, max_length=128)
    general: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    document: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    document_state: dict[str, Any] = Field(default_factory=dict)
    general_draft: str = Field(default="", max_length=12000)
    general_active_id: str | None = None
    document_draft: str = Field(default="", max_length=12000)


@router.get("")
def list_conversations(request: Request, assistant: Literal["general", "document"], q: str = Query(default="", max_length=160), offset: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
    repo = request.app.state.conversation_repository
    rows, total = repo.list(request.state.user_id, assistant, q, offset, limit)
    # The full trees are returned for restoration; local pagination bounds response size.
    for row in rows:
        full = repo.get(request.state.user_id, assistant, row["id"])
        if full:
            row.update(full)
    return {"items": rows, "total": total, "offset": offset, "limit": limit}


@router.get("/{assistant}/{conversation_id}")
def get_conversation(request: Request, assistant: Literal["general", "document"], conversation_id: str) -> dict[str, Any]:
    value = request.app.state.conversation_repository.get(request.state.user_id, assistant, conversation_id)
    if value is None:
        raise HTTPException(404, "Conversation not found")
    return value


@router.put("/{assistant}/{conversation_id}")
def save_conversation(request: Request, assistant: Literal["general", "document"], conversation_id: str, body: ConversationWrite) -> dict[str, Any]:
    if assistant != body.assistant or conversation_id != body.conversation.get("id"):
        raise HTTPException(422, "Conversation scope does not match request")
    if assistant == "document":
        documents = request.app.state.document_repository
        if any(not documents.get_document(request.state.user_id, document_id) for document_id in body.selected_document_ids):
            raise HTTPException(422, "Selected documents must belong to the signed-in account")
    elif body.selected_document_ids:
        raise HTTPException(422, "General conversations cannot select documents")
    try:
        payload = body.model_dump()
        return request.app.state.conversation_repository.save(request.state.user_id, assistant, payload, body.idempotency_key)
    except Exception as exc:
        # No conversation body is logged or reflected in error responses.
        logger.warning("Conversation write failed error_type=%s", type(exc).__name__)
        raise HTTPException(422, "Conversation could not be saved") from exc


@router.delete("/{assistant}/{conversation_id}", status_code=204)
def delete_conversation(request: Request, assistant: Literal["general", "document"], conversation_id: str) -> None:
    if not request.app.state.conversation_repository.delete(request.state.user_id, assistant, conversation_id):
        raise HTTPException(404, "Conversation not found")


@router.post("/{assistant}/{conversation_id}/usage", status_code=204)
def record_usage(request: Request, assistant: Literal["general", "document"], conversation_id: str, body: UsageWrite) -> None:
    try:
        request.app.state.conversation_repository.record_usage(request.state.user_id, assistant, conversation_id, body.request_id, body.model_dump())
    except KeyError as exc:
        raise HTTPException(404, "Conversation not found") from exc


@router.post("/import")
def import_browser_history(request: Request, body: ImportRequest) -> dict[str, Any]:
    repo = request.app.state.conversation_repository
    incoming: list[tuple[str, dict[str, Any]]] = []
    discarded_source_selection_count = 0
    for assistant, items in (("general", body.general), ("document", body.document)):
        for item in items:
            ConversationWrite.model_validate({"assistant": assistant, "conversation": item})
    for assistant, items, draft in (("general", body.general, body.general_draft), ("document", body.document, body.document_draft)):
        for tree in items:
            if not isinstance(tree, dict) or not isinstance(tree.get("id"), str):
                continue
            per_conversation = body.document_state.get("selectedByConversation", {}).get(tree["id"], []) if assistant == "document" else []
            documents = request.app.state.document_repository
            valid_selections = [document_id for document_id in per_conversation
                                if isinstance(document_id, str) and documents.get_document(request.state.user_id, document_id)] if isinstance(per_conversation, list) else []
            discarded_source_selection_count += len(per_conversation) - len(valid_selections) if isinstance(per_conversation, list) else 0
            prefs = {key: body.document_state.get(key) for key in ("mode", "strategy", "topK") if assistant == "document" and key in body.document_state}
            payload = ConversationWrite.model_validate({"assistant": assistant, "conversation": tree, "preferences": prefs,
                "selected_document_ids": valid_selections,
                "draft": draft if (assistant == "general" and tree.get("id") == body.general_active_id) or (assistant == "document" and tree.get("id") == body.document_state.get("activeId")) else "",
                "status": "interrupted" if any(n.get("state") == "streaming" for n in tree.get("nodes", {}).values() if isinstance(n, dict)) else "completed"}).model_dump()
            incoming.append((assistant, payload))
    imported, already_imported = repo.import_batch(request.state.user_id, body.import_key, incoming)
    return {"imported": imported, "already_imported": already_imported,
            "discarded_source_selection_count": discarded_source_selection_count}
