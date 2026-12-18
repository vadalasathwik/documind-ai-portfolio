from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from pydantic import ValidationError

from app.main import create_app
from app.agent_runtime.registry import default_agent_registry
from app.medical.qa import MedicalChatWorkflow
from app.medical.rag import medical_rag_id
from app.medical.routes import MedicalQuestion
from app.medical.routes import _workspace_index_fields
from app.rag.errors import RagError
from runtime_test_helpers import make_test_settings


def install_projection_test_workflow(app, repository):
    class NeverAnswer:
        async def prepare(self, *_args, **_kwargs):
            raise AssertionError("projection rejection must precede answer preparation")

    runtime = app.state.execution_runtime
    runtime.agents = default_agent_registry(medical_ingestion_enabled=True, medical_chat_enabled=True)
    runtime.workflows.register(MedicalChatWorkflow(NeverAnswer(), repository))


def install_synthetic_active_source(monkeypatch, repository, owner_id, record_id, document_id):
    """Back fake ready-document fixtures with the source lease's required identity."""
    original = repository.active_document

    def active_document(requested_owner, requested_document):
        if requested_owner == owner_id and requested_document == document_id:
            return {"owner_id": owner_id, "record_id": record_id, "document_id": document_id,
                    "processing_status": "ready"}
        return original(requested_owner, requested_document)

    monkeypatch.setattr(repository, "active_document", active_document)


@pytest.mark.asyncio
async def test_medical_routes_enforce_owner_csrf_origin_and_domain_isolation(tmp_path):
    settings = make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            for index, client in enumerate(clients):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                response = await client.post("/api/auth/register", headers=base,
                    json={"username": f"synthetic-medical-{index}", "password": "synthetic-password-123"})
                assert response.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": response.json()["csrf_token"]})
            owner_a = await clients[0].get("/api/auth/session", headers=headers[0])
            owner_id = owner_a.json()["user"]["id"]
            private_collection = await clients[0].post("/api/medical/records", headers=headers[0])
            assert private_collection.status_code == 201
            foreign_question = await clients[1].post("/api/medical/chat", headers=headers[1], json={
                "question": "What does the uploaded report say?",
                "record_id": private_collection.json()["record"]["record_id"],
            })
            assert foreign_question.status_code == 404
            assert foreign_question.json()["error"]["code"] == "medical_collection_not_found"
            empty_question = await clients[0].post("/api/medical/chat", headers=headers[0], json={
                "question": "What does the uploaded report say?",
                "record_id": private_collection.json()["record"]["record_id"],
            })
            assert empty_question.status_code == 409
            document_id, report_id, observation_id = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
            repository = app.state.medical_repository
            repository.create_upload(owner_id=owner_id, record_id=uuid.uuid4().hex, document={
                "document_id": document_id, "original_filename": "synthetic-report.txt", "file_type": "txt", "file_size": 20,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{owner_id}/{document_id}.txt"})
            stored_path = app.state.medical_processing.storage.path_for_key(f"{owner_id}/{document_id}.txt")
            stored_path.parent.mkdir(parents=True, exist_ok=True)
            stored_path.write_text("Synthetic source evidence", encoding="utf-8")
            repository.set_document_status(owner_id, document_id, "processing")
            values = {"analyte_name":"Fictional analyte","result_kind":"qualitative","result_state":"present",
                "measurement_text":"negative","numeric_value":None,"qualitative_term":"negative","unit_state":"missing","unit_text":None,
                "range_state":"missing","range_lower":None,"range_upper":None,"lower_inclusive":True,"upper_inclusive":True,
                "range_text":None,"range_unit_state":"missing","range_unit_text":None,"reported_flag_label":None,
                "reported_flag_meaning":None,"comparison_outcome":"not_assessable","comparison_reason_codes":["qualitative_result_not_numeric"],
                "evidence_validation_state":"validated"}
            report = {"report_id":report_id,"category_state":"present","category":"laboratory","report_date_state":"missing",
                "report_date":None,"original_report_date_text":None,"title":"Synthetic report","evidence":[]}
            observations = [{"observation_id":observation_id,"values":values,"evidence":[{"evidence_id":uuid.uuid4().hex,
                "original_extracted_text":"Fictional analyte: negative.","original_measurement_text":"negative",
                "extraction_method":"text_layer","validation_state":"validated"}]}]
            assert repository.persist_extraction(owner_id, document_id, report, observations)

            capability = (await clients[0].get("/api/medical/status", headers=headers[0])).json()
            assert capability["enabled"] is True
            assert capability["readiness"] == "vector_database_unavailable"
            own_docs = await clients[0].get("/api/medical/documents", headers=headers[0])
            own_reports = await clients[0].get("/api/medical/reports", headers=headers[0])
            assert [item["document_id"] for item in own_docs.json()["documents"]] == [document_id]
            assert own_reports.json()["reports"][0]["report_id"] == report_id
            assert (await clients[0].get(f"/api/medical/reports/{report_id}", headers=headers[0])).status_code == 200
            assert (await clients[0].get(f"/api/medical/documents/{document_id}", headers=headers[0])).status_code == 200
            original = await clients[0].get(f"/api/medical/documents/{document_id}/download", headers=headers[0])
            assert original.status_code == 200
            assert original.headers["content-type"] == "text/plain; charset=utf-8"
            assert original.headers["content-disposition"].startswith("inline;")
            assert (await clients[0].get("/api/documents?limit=100", headers=headers[0])).json()["total"] == 0

            assert (await clients[1].get("/api/medical/documents", headers=headers[1])).json()["documents"] == []
            assert (await clients[1].get(f"/api/medical/documents/{document_id}", headers=headers[1])).status_code == 404
            assert (await clients[1].get(f"/api/medical/documents/{document_id}/download", headers=headers[1])).status_code == 404
            assert (await clients[1].get(f"/api/medical/reports/{report_id}", headers=headers[1])).status_code == 404
            assert (await clients[1].delete(f"/api/medical/documents/{document_id}", headers=headers[1])).status_code == 404
            assert (await clients[1].post(f"/api/medical/observations/{observation_id}/confirm", headers=headers[1])).status_code == 404
            assert (await clients[1].get(f"/api/medical/observations/{observation_id}/revisions", headers=headers[1])).status_code == 404

            no_csrf = {key: value for key, value in headers[0].items() if key != "X-DocuMind-CSRF"}
            assert (await clients[0].post(f"/api/medical/observations/{observation_id}/confirm", headers=no_csrf)).status_code == 403
            bad_origin = {**headers[0], "Origin": "https://example.invalid"}
            assert (await clients[0].get("/api/medical/documents", headers=bad_origin)).status_code == 403
            corrected = await clients[0].post(f"/api/medical/observations/{observation_id}/correct", headers=headers[0], json={
                "analyte_name": "Fictional analyte", "measurement_text": "not detected", "numeric_value": None,
                "qualitative_term": "not detected", "unit_state": "missing", "unit_text": None,
                "reason": "Synthetic review correction",
            })
            assert corrected.status_code == 200
            assert corrected.json()["confirmation_state"] == "corrected"
            assert corrected.json()["current_measurement_text"] == "not detected"
            detail = (await clients[0].get(f"/api/medical/reports/{report_id}", headers=headers[0])).json()
            observation = detail["observations"][0]
            assert observation["original_measurement_text"] == "negative"
            assert observation["current_measurement_text"] == "not detected"
            revisions = await clients[0].get(f"/api/medical/observations/{observation_id}/revisions", headers=headers[0])
            assert revisions.status_code == 200 and len(revisions.json()["revisions"]) == 2
            await clients[0].post("/api/auth/logout", headers=headers[0])
            assert (await clients[0].get("/api/medical/documents", headers=headers[0])).status_code == 401
        finally:
            for client in clients:
                await client.aclose()


@pytest.mark.asyncio
async def test_medical_chat_rejects_sqlite_ready_source_when_vector_projection_is_missing(tmp_path, monkeypatch):
    app = create_app(make_test_settings(data_dir=tmp_path / "isolated-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=base,
                json={"username": "synthetic-index-owner", "password": "synthetic-password-123"})
            assert registered.status_code == 200
            headers = {**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]}
            owner_id = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            created = await client.post("/api/medical/records", headers=headers)
            assert created.status_code == 201
            record_id = created.json()["record"]["record_id"]
            document_id = "synthetic-document"
            rag_id = medical_rag_id(owner_id, record_id, document_id)
            repository = app.state.medical_repository
            repository.create_upload(owner_id=owner_id, record_id=record_id, document={
                "document_id": document_id, "original_filename": "synthetic-report.txt", "file_type": "txt",
                "file_size": 22, "sha256": "a" * 64, "storage_key": f"{owner_id}/{document_id}.txt",
            })
            repository.set_document_status(owner_id, document_id, "ready")
            repository.set_document_index(owner_id, record_id, document_id, rag_id, "a" * 64, "ready", 100)
            repository.replace_document_chunks(owner_id, record_id, document_id, rag_id, "a" * 64, [{
                "chunk_id": "synthetic-chunk", "ordinal": 0, "content_hash": "b" * 64,
                "chunk_text": "Synthetic report content", "page_number": 1, "section_heading": "Report",
                "source_label": "Report",
            }])

            class MissingProjection:
                indexer = SimpleNamespace(ready=True, model_version_id=1)

                async def persisted_states(self, requested_owner, rows):
                    assert requested_owner == owner_id
                    assert [row["document_id"] for row in rows] == [document_id]
                    return {rag_id: {"status": "missing", "ready": False}}

            app.state.medical_indexing = MissingProjection()
            app.state.rag_available = True
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda owner, requested: [{
                "document_id": document_id, "record_id": requested, "processing_status": "ready", "index_status": "ready",
            }])
            install_projection_test_workflow(app, repository)
            response = await client.post("/api/medical/chat", headers=headers, json={
                "question": "Summarize this synthetic report.", "record_id": record_id,
            })

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "indexing_not_ready"
    assert "retry its indexing" in response.json()["error"]["message"]


@pytest.mark.parametrize(("projection", "expected_status", "expected_progress", "expected_indexed", "expected_error"), [
    ({"status": "ready", "ready": True, "progress": 100, "chunk_count": 1, "embedding_count": 1}, "ready", 100, True, None),
    ({"status": "queued", "ready": False, "progress": 0}, "queued", 0, False, None),
    ({"status": "indexing", "ready": False, "progress": 55}, "indexing", 55, False, None),
    ({"status": "failed", "ready": False, "progress": 0, "error_code": "indexing_failed"}, "failed", 0, False, "indexing_failed"),
    ({"status": "cancelled", "ready": False, "progress": 0}, "cancelled", 0, False, None),
    ({"status": "stale", "ready": False, "progress": 100}, "stale", 100, False, None),
    ({"status": "missing", "ready": False}, "missing", None, False, None),
    ({"status": "incomplete", "ready": False}, "incomplete", None, False, None),
    ({"status": "unavailable", "ready": False}, "unavailable", None, False, None),
    ({"status": "unavailable", "ready": True, "progress": 100}, "unavailable", 100, False, None),
    ({"status": "ready", "ready": True}, "incomplete", None, False, None),
    ({"status": "unknown", "ready": True, "progress": 100}, "unavailable", 100, False, None),
])
def test_medical_workspace_projection_contract(projection, expected_status, expected_progress, expected_indexed, expected_error):
    row = {"index_status": "ready", "index_progress": 100, "index_error_code": None}
    result = _workspace_index_fields(projection, row)
    assert result["index_status"] == expected_status
    assert result["index_progress"] == expected_progress
    assert result["indexed"] is expected_indexed
    assert result["index_error_code"] == expected_error


@pytest.mark.asyncio
@pytest.mark.parametrize(("database_failure", "expected_error"), [(False, None), (True, "vector_database_unavailable")])
async def test_medical_workspace_keeps_partial_unavailable_projection_fail_closed(tmp_path, monkeypatch,
                                                                                  database_failure, expected_error):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=base,
                json={"username": "synthetic-workspace-unavailable", "password": "synthetic-password-123"})
            headers = {**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]}
            owner = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            record = (await client.post("/api/medical/records", headers=headers)).json()["record"]
            document_id = "synthetic-unavailable-document"
            rag_id = medical_rag_id(owner, record["record_id"], document_id)
            row = {
                "document_id": document_id, "record_id": record["record_id"],
                "original_filename": "synthetic-report.pdf", "file_type": "pdf", "file_size": 12,
                "uploaded_at": "2026-12-17T00:00:00+00:00", "processing_status": "ready",
                "extraction_error_code": None, "page_count": 1, "report_id": None,
                "category_state": None, "category": None, "report_title": None,
                "report_confirmation_state": None, "observations_awaiting_review": 0,
                "prescription_id": None, "prescription_confirmation_state": None,
                "medication_candidates_awaiting_review": 0, "classification": "needs_review",
                "storage_key": f"{owner}/{document_id}.pdf", "sha256": "a" * 64,
                "extracted_char_count": 24, "index_status": "ready", "index_progress": 100,
                "index_chunk_count": 1, "index_source_checksum": "a" * 64, "index_error_code": None,
            }
            monkeypatch.setattr(app.state.medical_repository, "list_workspace_documents", lambda *_args, **_kwargs: [row])

            class UnavailableProjection:
                async def persisted_states(self, _owner, _rows):
                    if database_failure:
                        raise psycopg.OperationalError("synthetic projection database unavailable")
                    return {rag_id: {"status": "unavailable", "ready": False}}

            app.state.medical_indexing = UnavailableProjection()
            response = await client.get("/api/medical/documents/workspace", headers=headers)

    assert response.status_code == 200, response.text
    document = response.json()["documents"][0]
    assert document["index_status"] == "unavailable"
    assert document["index_progress"] is None
    assert document["index_chunk_count"] == 0
    assert document["embedding_count"] == 0
    assert document["index_error_code"] == expected_error
    assert document["indexed"] is False
    assert document["available_to_ask_ai"] is False


@pytest.mark.parametrize("question", ["", " \t\n", "a" * 513, "a" * 4000])
def test_medical_question_schema_rejects_invalid_questions(question):
    with pytest.raises(ValidationError):
        MedicalQuestion(question=question)


@pytest.mark.parametrize("question", [None, 12, [], {}])
def test_medical_question_schema_rejects_non_string_values(question):
    with pytest.raises(ValidationError):
        MedicalQuestion(question=question)


def test_medical_question_schema_rejects_missing_question():
    with pytest.raises(ValidationError):
        MedicalQuestion()


@pytest.mark.parametrize("question, expected", [
    ("x", "x"),
    ("a" * 511, "a" * 511),
    ("a" * 512, "a" * 512),
    (" \tWhat changed?\n", "What changed?"),
    ("Line one\nLine two", "Line one\nLine two"),
    ("తెలుగు ప్రశ్న", "తెలుగు ప్రశ్న"),
    ("😀" * 512, "😀" * 512),
    (("e\u0301" * 256), ("e\u0301" * 256)),
])
def test_medical_question_normalizes_and_counts_unicode_code_points(question, expected):
    assert MedicalQuestion(question=question).question == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"question": ""}, {"question": " \t\n"}, {"question": "a" * 513}, {"question": "a" * 4000},
    {"question": None}, {"question": 12}, {},
], ids=["empty", "whitespace", "513", "4000", "null", "wrong-type", "missing"])
async def test_invalid_medical_question_rejected_before_collection_lookup(tmp_path, monkeypatch, payload):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-invalid-question", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            lookups = []
            monkeypatch.setattr(app.state.medical_repository, "records", lambda owner: lookups.append(owner) or [])

            response = await client.post("/api/medical/chat", headers=headers, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert lookups == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure_code", "expected_status", "expected_code"), [
    ("provider_unavailable", 503, "provider_unavailable"),
    ("model_unavailable", 503, "model_unavailable"),
    ("provider_timeout", 504, "provider_timeout"),
    ("embedding_timeout", 504, "embedding_timeout"),
    ("embedding_request_failed", 502, "embedding_request_failed"),
    ("inference_busy", 429, "inference_busy"),
    ("execution_budget_exceeded", 429, "execution_budget_exceeded"),
    ("session_expired", 401, "session_expired"),
    ("execution_conflict", 409, "execution_conflict"),
    ("index_model_stale", 409, "indexing_not_ready"),
    ("inference_failed", 500, "inference_failed"),
    ("untrusted_provider_code", 500, "internal_error"),
])
async def test_medical_runtime_failures_keep_safe_status_and_code(tmp_path, monkeypatch, failure_code, expected_status, expected_code):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-runtime-failure", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            created = await client.post("/api/medical/records", headers=headers)
            record_id = created.json()["record"]["record_id"]
            owner_id = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            repository = app.state.medical_repository
            document_id = "synthetic-document"
            rag_id = medical_rag_id(owner_id, record_id, document_id)
            monkeypatch.setattr(repository, "records", lambda owner: [{"record_id": record_id, "document_count": 1}])
            monkeypatch.setattr(repository, "record_exists", lambda owner, requested: requested == record_id)
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda owner, requested: [{
                "document_id": document_id, "record_id": record_id, "processing_status": "ready", "index_status": "ready",
            }])
            install_synthetic_active_source(monkeypatch, repository, owner_id, record_id, document_id)

            class ReadyIndexing:
                indexer = SimpleNamespace(ready=True, model_version_id=1)

                async def persisted_states(self, owner, rows):
                    return {rag_id: {"ready": True, "status": "ready"}}

            class FailedRuntime:
                def create_context(self, request, **kwargs):
                    return object(), None

                async def stream(self, context, workflow_id, payload, *, completion_callback=None):
                    yield SimpleNamespace(type="execution.failed", data=SimpleNamespace(
                        code=failure_code, message="secret database URL and patient content must never be returned"))

            app.state.medical_indexing = ReadyIndexing()
            app.state.rag_available = True
            app.state.execution_runtime = FailedRuntime()
            persisted = []
            monkeypatch.setattr(repository, "append_chat_turn", lambda *args: persisted.append(args))
            response = await client.post("/api/medical/chat", headers=headers,
                json={"question": "Summarize this synthetic report.", "record_id": record_id})

    body = response.json()
    assert response.status_code == expected_status
    assert body["error"]["code"] == expected_code
    assert body["error"]["request_id"]
    assert "secret" not in response.text and "patient content" not in response.text
    assert persisted == []


@pytest.mark.asyncio
async def test_existing_empty_medical_collection_is_conflict_but_missing_collection_is_not_found(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-empty-collection", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            created = await client.post("/api/medical/records", headers=headers)
            record_id = created.json()["record"]["record_id"]
            empty = await client.post("/api/medical/chat", headers=headers, json={
                "question": "Summarize the collection.", "record_id": record_id,
            })
            missing = await client.post("/api/medical/chat", headers=headers, json={
                "question": "Summarize the collection.", "record_id": "missing-synthetic-collection",
            })

    assert empty.status_code == 409 and empty.json()["error"]["code"] == "empty_collection"
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "medical_collection_not_found"


@pytest.mark.asyncio
@pytest.mark.parametrize(("vector_available", "embedding_ready", "error_code", "expected_code"), [
    (False, False, "database_unavailable", "vector_database_unavailable"),
    (False, False, "embedding_model_unavailable", "embedding_model_unavailable"),
])
async def test_medical_chat_readiness_failures_are_classified_before_projection_lookup(
    tmp_path, monkeypatch, vector_available, embedding_ready, error_code, expected_code,
):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": f"synthetic-readiness-{uuid.uuid4().hex[:10]}", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            created = await client.post("/api/medical/records", headers=headers)
            record_id = created.json()["record"]["record_id"]
            owner_id = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            repository = app.state.medical_repository
            document_id = "synthetic-document"
            rag_id = medical_rag_id(owner_id, record_id, document_id)
            monkeypatch.setattr(repository, "records", lambda owner: [{"record_id": record_id, "document_count": 1}])
            monkeypatch.setattr(repository, "record_exists", lambda owner, requested: requested == record_id)
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda owner, requested: [{
                "document_id": document_id, "record_id": record_id, "processing_status": "ready", "index_status": "ready",
            }])

            class ReadinessIndexing:
                indexer = SimpleNamespace(ready=embedding_ready, model_version_id=1 if embedding_ready else None)

                async def persisted_states(self, owner, rows):
                    raise AssertionError("projection must not be queried while readiness is unavailable")

            app.state.medical_indexing = ReadinessIndexing()
            app.state.rag_available = vector_available
            app.state.rag_error_code = error_code
            response = await client.post("/api/medical/chat", headers=headers, json={
                "question": "Summarize the collection.", "record_id": record_id,
            })

    assert response.status_code == 503
    assert response.json()["error"]["code"] == expected_code


@pytest.mark.asyncio
async def test_projection_database_error_is_safely_classified(tmp_path, monkeypatch):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-pg-outage", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            created = await client.post("/api/medical/records", headers=headers)
            record_id = created.json()["record"]["record_id"]
            owner_id = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            repository = app.state.medical_repository
            document_id = "synthetic-document"
            rag_id = medical_rag_id(owner_id, record_id, document_id)
            monkeypatch.setattr(repository, "records", lambda owner: [{"record_id": record_id, "document_count": 1}])
            monkeypatch.setattr(repository, "record_exists", lambda owner, requested: requested == record_id)
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda owner, requested: [{
                "document_id": document_id, "record_id": record_id, "processing_status": "ready", "index_status": "ready",
            }])

            class UnavailableProjection:
                indexer = SimpleNamespace(ready=True, model_version_id=1)

                async def persisted_states(self, owner, rows):
                    raise psycopg.OperationalError("postgres://private-user:secret@private-host/patient-db")

            app.state.medical_indexing = UnavailableProjection()
            app.state.rag_available = True
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda owner, requested: [{
                "document_id": document_id, "record_id": requested, "processing_status": "ready", "index_status": "ready",
            }])
            install_synthetic_active_source(monkeypatch, repository, owner_id, record_id, document_id)
            install_projection_test_workflow(app, repository)
            response = await client.post("/api/medical/chat", headers=headers, json={
                "question": "Summarize the collection.", "record_id": record_id,
            })

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "vector_database_unavailable"
    assert "secret" not in response.text and "patient-db" not in response.text


@pytest.mark.asyncio
async def test_medical_stream_emits_server_execution_id_before_projection_readiness(tmp_path, monkeypatch):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-medical-stream", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            record_id = (await client.post("/api/medical/records", headers=headers)).json()["record"]["record_id"]
            owner_id = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            repository = app.state.medical_repository
            document_id = "synthetic-stream-document"
            rag_id = medical_rag_id(owner_id, record_id, document_id)
            monkeypatch.setattr(repository, "records", lambda _owner: [{"record_id": record_id, "document_count": 1}])
            monkeypatch.setattr(repository, "record_exists", lambda _owner, requested: requested == record_id)
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda _owner, requested: [{
                "document_id": document_id, "record_id": requested, "processing_status": "ready", "index_status": "ready",
            }])
            install_synthetic_active_source(monkeypatch, repository, owner_id, record_id, document_id)

            class MissingProjection:
                indexer = SimpleNamespace(ready=True, model_version_id=1)

                async def persisted_states(self, owner, rows):
                    assert owner == owner_id
                    assert [item["document_id"] for item in rows] == [document_id]
                    return {rag_id: {"ready": False, "status": "missing"}}

            app.state.medical_indexing = MissingProjection()
            app.state.rag_available = True
            install_projection_test_workflow(app, repository)
            persisted = []
            monkeypatch.setattr(repository, "append_chat_turn", lambda *args: persisted.append(args))
            response = await client.post("/api/medical/chat/stream", headers=headers, json={
                "question": "Summarize this synthetic report.", "record_id": record_id,
            })

    assert response.status_code == 200
    body = response.text
    assert body.index("event: started") < body.index("event: error")
    assert '"request_id"' in body and '"code":"indexing_not_ready"' in body
    assert "synthetic-medical-stream" not in body
    assert persisted == []


@pytest.mark.asyncio
async def test_medical_cancel_endpoint_scopes_domain_and_masks_missing_execution(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-medical-cancel", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            owner_id = registered.json()["user"]["id"]

            class CancelRuntime:
                calls = []

                async def cancel_execution(self, owner, request_id, *, expected_domain=None):
                    self.calls.append((owner, request_id, expected_domain))
                    return {
                        "medical-execution": "accepted",
                        "finalizing-execution": "finalizing",
                        "finished-execution": "finished",
                    }.get(request_id, "not_found")

            runtime = CancelRuntime()
            app.state.execution_runtime = runtime
            accepted = await client.post("/api/medical/executions/medical-execution/cancel", headers=headers)
            repeated = await client.post("/api/medical/executions/medical-execution/cancel", headers=headers)
            finalizing = await client.post("/api/medical/executions/finalizing-execution/cancel", headers=headers)
            finished = await client.post("/api/medical/executions/finished-execution/cancel", headers=headers)
            missing = await client.post("/api/medical/executions/other-domain-or-owner/cancel", headers=headers)

    assert accepted.status_code == repeated.status_code == 202
    assert finalizing.status_code == finished.status_code == 409
    conflict_message = "This Medical execution is finishing or has finished. Its stream reports whether it completed, was cancelled, or failed."
    assert finalizing.json()["error"]["message"] == finished.json()["error"]["message"] == conflict_message
    assert missing.status_code == 404
    assert runtime.calls == [
        (owner_id, "medical-execution", "medical"),
        (owner_id, "medical-execution", "medical"),
        (owner_id, "finalizing-execution", "medical"),
        (owner_id, "finished-execution", "medical"),
        (owner_id, "other-domain-or-owner", "medical"),
    ]


@pytest.mark.asyncio
async def test_valid_512_code_point_question_reaches_mocked_workflow_and_persists_only_on_success(tmp_path, monkeypatch):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=headers,
                json={"username": "synthetic-valid-boundary", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
            created = await client.post("/api/medical/records", headers=headers)
            record_id = created.json()["record"]["record_id"]
            owner_id = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            repository = app.state.medical_repository
            document_id = "synthetic-document"
            rag_id = medical_rag_id(owner_id, record_id, document_id)
            monkeypatch.setattr(repository, "records", lambda owner: [{"record_id": record_id, "document_count": 1}])
            monkeypatch.setattr(repository, "record_exists", lambda owner, requested: requested == record_id)
            monkeypatch.setattr(repository, "ready_documents_for_record", lambda owner, requested: [{
                "document_id": document_id, "record_id": record_id, "processing_status": "ready", "index_status": "ready",
            }])
            install_synthetic_active_source(monkeypatch, repository, owner_id, record_id, document_id)

            class ReadyIndexing:
                indexer = SimpleNamespace(ready=True, model_version_id=1)

                async def persisted_states(self, owner, rows):
                    return {rag_id: {"ready": True, "status": "ready"}}

            class SuccessfulRuntime:
                seen_question = None

                def create_context(self, request, **kwargs):
                    return object(), None

                async def stream(self, context, workflow_id, payload, *, completion_callback=None):
                    self.seen_question = payload.request.question
                    result = {
                        "answer": {"answer": "Synthetic answer.", "citations": [], "insufficient_evidence": True},
                    }
                    if completion_callback:
                        completion_callback(result)
                    yield SimpleNamespace(type="execution.completed", data=SimpleNamespace(result=result))

            fake_runtime = SuccessfulRuntime()
            app.state.medical_indexing = ReadyIndexing()
            app.state.rag_available = True
            app.state.execution_runtime = fake_runtime
            persisted = []
            monkeypatch.setattr(repository, "append_chat_turn_for_epoch", lambda *args: persisted.append(args))
            question = "😀" * 512
            response = await client.post("/api/medical/chat", headers=headers, json={
                "question": f" \t{question}\n", "record_id": record_id,
            })

    assert response.status_code == 200, response.text
    assert fake_runtime.seen_question == question
    assert len(persisted) == 1 and persisted[0][3] == question
