"""Endpoint-level owner isolation probes using only synthetic temporary resources."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import UploadFile

from app.main import create_app
from app.rag.database import current_owner_id
from app.rag.retrieval import RetrievalService
from runtime_test_helpers import make_test_settings


class _RagRepository:
    def __init__(self, owner_id: str, job_id: str) -> None:
        self.owner_id = owner_id
        self.job_id = job_id

    async def state(self, _document_id: str):
        return None

    async def get_job(self, job_id: str):
        return {"id": job_id} if current_owner_id.get() == self.owner_id and job_id == self.job_id else None

    async def cancel_job(self, _job_id: str):
        return False


class _Indexer:
    ready = True
    model_identity = ("nomic-embed-text:latest", "synthetic-digest")
    model_version_id = 1
    error_code = None

    async def cancel(self, _job_id: str):
        return False


class _Embeddings:
    async def embed_batch(self, *_args, **_kwargs):
        raise AssertionError("foreign scope must be rejected before embedding")


def _tree(conversation_id: str, text: str, owner_hint: str | None = None) -> dict:
    node_id = f"{conversation_id}-user"
    tree = {
        "id": conversation_id,
        "title": text,
        "nodes": {
            node_id: {
                "id": node_id,
                "conversationId": conversation_id,
                "parentId": None,
                "role": "user",
                "content": text,
                "createdAt": "2026-12-11T00:00:00Z",
                "childIds": [],
                "selectedChildId": None,
            }
        },
        "rootMessageIds": [node_id],
        "selectedRootId": node_id,
    }
    if owner_hint:
        tree["owner_id"] = owner_hint
    return tree


@pytest.mark.asyncio
async def test_owner_boundary_matrix_covers_conversation_document_job_and_rag_routes(tmp_path: Path) -> None:
    settings = make_test_settings(data_dir=tmp_path / "runtime")
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        clients = [
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")
            for _ in range(2)
        ]
        try:
            headers: list[dict[str, str]] = []
            for client, username in zip(clients, ("matrix-owner-a", "matrix-owner-b"), strict=True):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                response = await client.post(
                    "/api/auth/register", headers=base,
                    json={"username": username, "password": "synthetic-password-123"},
                )
                assert response.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": response.json()["csrf_token"]})

            owner_a = app.state.auth_repository.validate_session(clients[0].cookies.get("documind_session"))
            assert owner_a is not None
            document_id = "a" * 32
            job_id = "b" * 32
            record = await app.state.document_jobs.documents.upload(
                UploadFile(filename="synthetic-owner-only.txt", file=BytesIO(b"synthetic private evidence")),
                owner_a.user_id,
            )
            document_id = record["document"].id
            job_id = record["job_id"]
            key = app.state.document_repository.get_storage_key(owner_a.user_id, document_id)
            assert key
            app.state.document_storage.path_for_key(key).write_bytes(b"synthetic private evidence")
            app.state.document_repository.store_extraction(
                owner_a.user_id, document_id,
                [{"id": "c" * 32, "document_id": document_id, "ordinal": 0, "kind": "text",
                  "source_label": "Section 1", "text": "Synthetic private evidence", "page_number": None,
                  "heading": None, "start_char": 0, "end_char": 26}],
                [{"id": "d" * 36, "document_id": document_id, "ordinal": 0, "text": "Synthetic private evidence",
                  "estimated_tokens": 26, "page_number": None, "heading": None, "start_char": 0, "end_char": 26}],
                page_count=None, char_count=26, token_count=26, duration_ms=1, warnings=[], file_metadata={},
            )
            app.state.document_repository.mark_index_ready(owner_a.user_id, document_id)
            app.state.document_repository.finish_job(owner_a.user_id, job_id, "ready")

            conversation_id = "synthetic-owner-a-conversation"
            tree = _tree(conversation_id, "synthetic owner A private marker")
            saved = await clients[0].put(
                f"/api/conversations/general/{conversation_id}", headers=headers[0],
                json={"assistant": "general", "conversation": tree, "selected_document_ids": []},
            )
            assert saved.status_code == 200

            app.state.rag_available = True
            app.state.rag_services = (_RagRepository(owner_a.user_id, job_id), _Indexer(), RetrievalService(
                settings, app.state.document_repository, _RagRepository(owner_a.user_id, job_id), _Embeddings(), 1,
            ), object())
            app.state.agentic_rag_service = object()

            owner_list = await clients[0].get("/api/documents", headers=headers[0])
            assert owner_list.status_code == 200 and [row["id"] for row in owner_list.json()["documents"]] == [document_id]
            assert (await clients[0].get(f"/api/documents/{document_id}/download", headers=headers[0])).status_code == 200

            b = clients[1]
            h = headers[1]
            assert (await b.get("/api/conversations/general/" + conversation_id, headers=h)).status_code == 404
            assert (await b.get("/api/conversations?assistant=general&q=private%20marker", headers=h)).json()["total"] == 0
            assert (await b.delete("/api/conversations/general/" + conversation_id, headers=h)).status_code == 404
            assert (await b.post(
                f"/api/conversations/general/{conversation_id}/usage", headers=h,
                json={"request_id": "synthetic-foreign-usage", "model": "qwen3.5:9b", "strategy": "standard"},
            )).status_code == 404
            # An owner field supplied in an untrusted payload is ignored; the composite
            # owner key means this cannot replace the other account's conversation.
            foreign_copy = await b.put(
                f"/api/conversations/general/{conversation_id}", headers=h,
                json={"assistant": "general", "owner_id": owner_a.user_id,
                      "conversation": _tree(conversation_id, "synthetic owner B copy", owner_a.user_id)},
            )
            assert foreign_copy.status_code == 200
            assert (await clients[0].get(f"/api/conversations/general/{conversation_id}", headers=headers[0])).json()["conversation"]["title"] == "synthetic owner A private marker"

            assert (await b.get("/api/documents", headers=h)).json()["total"] == 0
            for path in (
                f"/api/documents/{document_id}", f"/api/documents/{document_id}/sections",
                f"/api/documents/{document_id}/chunks", f"/api/documents/{document_id}/summaries",
                f"/api/documents/{document_id}/download", f"/api/documents/jobs/{job_id}",
            ):
                response = await b.get(path, headers=h)
                assert response.status_code == 404, (path, response.status_code, response.text)
            for path, payload in (
                (f"/api/documents/{document_id}/summary", {"mode": "overview"}),
                (f"/api/documents/{document_id}/retry", {}),
                (f"/api/documents/{document_id}/cancel", {}),
                (f"/api/documents/jobs/{job_id}/cancel", {}),
            ):
                response = await b.post(path, headers=h, json=payload)
                assert response.status_code == 404, (path, response.status_code, response.text)
            assert (await b.delete(f"/api/documents/{document_id}", headers=h)).status_code == 404

            assert (await b.get(f"/api/rag/documents/{document_id}/index", headers=h)).status_code == 404
            assert (await b.post(f"/api/rag/documents/{document_id}/index", headers=h, json={"force": False})).status_code == 404
            for strategy in ("semantic", "keyword", "hybrid"):
                response = await b.post("/api/rag/search", headers=h, json={
                    "query": "synthetic private evidence", "document_ids": [document_id], "strategy": strategy,
                })
                assert response.status_code == 404, (strategy, response.text)
            for mode in ("standard", "agentic", "auto"):
                response = await b.post("/api/rag/chat", headers=h, json={
                    "question": "What is in the private document?", "document_ids": [document_id], "mode": mode,
                })
                assert response.status_code == 404, (mode, response.text)
            foreign_cancel = await b.post(f"/api/rag/jobs/{job_id}/cancel", headers=h)
            unknown_cancel = await b.post("/api/rag/jobs/00000000-0000-0000-0000-000000000000/cancel", headers=h)
            assert foreign_cancel.status_code == unknown_cancel.status_code == 404
            assert foreign_cancel.json()["error"]["code"] == unknown_cancel.json()["error"]["code"] == "index_job_not_found"
            assert foreign_cancel.json()["error"]["message"] == unknown_cancel.json()["error"]["message"]
        finally:
            await clients[0].aclose()
            await clients[1].aclose()
