from __future__ import annotations

import uuid

import httpx
import pytest

from app.main import create_app
from runtime_test_helpers import make_test_settings


def _persist(repository, owner: str, record: str, *, result_kind: str, value: str | None,
             analyte: str, report_date: str | None, flag: str | None = None, category: str = "laboratory") -> tuple[str, str]:
    document_id, report_id, observation_id = (uuid.uuid4().hex for _ in range(3))
    repository.create_upload(owner_id=owner, record_id=record, document={
        "document_id": document_id, "original_filename": f"synthetic-{analyte}.txt", "file_type": "txt", "file_size": 30,
        "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{owner}/{document_id}.txt"})
    repository.set_document_status(owner, document_id, "processing")
    numeric = result_kind == "numeric"
    val = {"analyte_name": analyte, "result_kind": result_kind, "result_state": "present",
        "measurement_text": value if numeric else "Negative", "numeric_value": value,
        "qualitative_term": None if numeric else "Negative", "unit_state": "present" if numeric else "missing",
        "unit_text": "mmol/L" if numeric else None, "range_state": "present" if numeric else "missing",
        "range_lower": "10" if numeric else None, "range_upper": "20" if numeric else None,
        "lower_inclusive": True, "upper_inclusive": True, "range_text": "10–20 mmol/L" if numeric else None,
        "range_unit_state": "present" if numeric else "missing", "range_unit_text": "mmol/L" if numeric else None,
        "reported_flag_label": flag, "reported_flag_meaning": "high" if flag else None,
        "comparison_outcome": "below_supplied_range" if numeric else "not_assessable",
        "comparison_reason_codes": [], "evidence_validation_state": "validated"}
    report = {"report_id": report_id, "category_state": "present", "category": category,
        "report_date_state": "present" if report_date else "missing", "report_date": report_date,
        "original_report_date_text": report_date, "title": f"Synthetic {analyte} report", "evidence": []}
    observation = {"observation_id": observation_id, "values": val, "evidence": [{"evidence_id": uuid.uuid4().hex,
        "original_extracted_text": f"{analyte}: {value or 'Negative'}", "original_measurement_text": value or "Negative",
        "original_unit_text": "mmol/L" if numeric else None, "extraction_method": "text_layer", "validation_state": "validated"}]}
    assert repository.persist_extraction(owner, document_id, report, [observation])
    return report_id, observation_id


@pytest.mark.asyncio
async def test_laboratory_reads_are_record_and_owner_scoped_and_deterministic(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            owners = []
            for index, client in enumerate(clients):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                login = await client.post("/api/auth/register", headers=base,
                    json={"username": f"synthetic-lab-owner-{index}", "password": "synthetic-password-123"})
                assert login.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": login.json()["csrf_token"]})
                owners.append((await client.get("/api/auth/session", headers=headers[-1])).json()["user"]["id"])
            repo = app.state.medical_repository
            record_a, record_b, record_other_owner = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
            first_report, below_id = _persist(repo, owners[0], record_a, result_kind="numeric", value="9.00", analyte="Fictional sodium", report_date="2026-01-02")
            attached_document = uuid.uuid4().hex
            attached = repo.create_upload(owner_id=owners[0], record_id=record_a, require_existing_record=True, document={
                "document_id": attached_document, "original_filename": "synthetic-attached-report.txt", "file_type": "txt", "file_size": 20,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{owners[0]}/{attached_document}.txt"})
            assert attached["record_id"] == record_a
            with pytest.raises(ValueError):
                repo.create_upload(owner_id=owners[1], record_id=record_a, require_existing_record=True, document={
                    "document_id": uuid.uuid4().hex, "original_filename": "foreign-record.txt", "file_type": "txt", "file_size": 20,
                    "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{owners[1]}/{uuid.uuid4().hex}.txt"})
            conflict_report, conflict_id = _persist(repo, owners[0], record_a, result_kind="numeric", value="15", analyte="Fictional potassium", report_date="2026-02-03", flag="H")
            _persist(repo, owners[0], record_a, result_kind="qualitative", value=None, analyte="Fictional antigen", report_date=None)
            _persist(repo, owners[0], record_a, result_kind="numeric", value="12", analyte="Fictional imaging-associated value", report_date="2026-04-01", category="imaging")
            _persist(repo, owners[0], record_b, result_kind="numeric", value="11", analyte="Other record value", report_date="2026-03-01")
            _persist(repo, owners[1], record_other_owner, result_kind="numeric", value="12", analyte="Other owner value", report_date="2026-03-02")

            records = (await clients[0].get("/api/medical/laboratory/records", headers=headers[0])).json()["records"]
            assert {item["record_id"] for item in records} == {record_a, record_b}
            assert len([item for item in records if item["record_id"] == record_a]) == 1
            listed = await clients[0].get("/api/medical/laboratory/observations", headers=headers[0], params={"record_id": record_a, "limit": 2})
            assert listed.status_code == 200
            payload = listed.json()
            assert payload["total"] == 3 and len(payload["observations"]) == 2
            assert payload["observations"][0]["report_id"] == conflict_report
            assert payload["observations"][0]["comparison_outcome"] == "requires_confirmation"
            assert payload["observations"][0]["evidence"][0]["original_extracted_text"]
            all_categories = await clients[0].get("/api/medical/laboratory/observations", headers=headers[0], params={"record_id": record_a, "category": "all"})
            assert all_categories.status_code == 200 and all_categories.json()["total"] == 4

            summary_before = (await clients[0].get(f"/api/medical/laboratory/records/{record_a}/summary", headers=headers[0])).json()["summary"]
            assert summary_before["total_observations"] == 3
            assert summary_before["observations_awaiting_review"] == 3
            assert summary_before["qualitative_observations"] == 1
            assert summary_before["eligible_confirmed_observations"] == 0

            assert (await clients[0].post(f"/api/medical/observations/{below_id}/confirm", headers=headers[0])).status_code == 200
            assert (await clients[0].post(f"/api/medical/observations/{conflict_id}/confirm", headers=headers[0])).status_code == 200
            understanding_response = await clients[0].get(f"/api/medical/records/{record_a}/understanding", headers=headers[0])
            assert understanding_response.status_code == 200
            patient_view = understanding_response.json()["understanding"]
            sodium = next(item for item in patient_view["laboratory_findings"] if item["observation_id"] == below_id)
            assert sodium["assessment"] == "below_supplied_range"
            assert sodium["report_interval"] == "10–20 mmol/L"
            assert sodium["source_document_id"] and sodium["evidence"]
            assert patient_view["model_calls"] == 0
            summary = (await clients[0].get(f"/api/medical/laboratory/records/{record_a}/summary", headers=headers[0])).json()["summary"]
            assert summary["confirmed_observations"] == 2
            assert summary["eligible_confirmed_observations"] == 1
            assert summary["below_supplied_range"] == 1
            assert summary["within_supplied_range"] == 0
            assert summary["conflicting_report_flags"] == 1

            filtered = await clients[0].get("/api/medical/laboratory/observations", headers=headers[0], params={
                "record_id": record_a, "range_status": "below_supplied_range", "search": "sodium"})
            assert filtered.status_code == 200 and filtered.json()["total"] == 1
            assert filtered.json()["observations"][0]["observation_id"] == below_id
            assert (await clients[0].get("/api/medical/laboratory/observations", headers=headers[0], params={"record_id": record_b})).json()["total"] == 1
            assert (await clients[1].get("/api/medical/laboratory/observations", headers=headers[1], params={"record_id": record_a})).status_code == 404
            assert (await clients[1].get(f"/api/medical/laboratory/records/{record_a}/summary", headers=headers[1])).status_code == 404
            assert (await clients[1].get(f"/api/medical/laboratory/observations/{below_id}", headers=headers[1])).status_code == 404
            assert (await clients[0].get(f"/api/medical/laboratory/observations/{below_id}", headers=headers[0])).json()["observation"]["eligible_for_range_summary"] is True
            first_report_detail = await clients[0].get(f"/api/medical/reports/{first_report}", headers=headers[0])
            assert first_report_detail.status_code == 200
            assert (await clients[0].get(f"/api/medical/reports/{conflict_report}", headers=headers[0])).status_code == 200

            corrected = await clients[0].post(f"/api/medical/observations/{below_id}/correct", headers=headers[0], json={
                "analyte_name": "Fictional sodium", "measurement_text": "11 mmol/L", "numeric_value": "11",
                "qualitative_term": None, "unit_state": "present", "unit_text": "mmol/L", "reason": "Synthetic correction",
            })
            assert corrected.status_code == 200
            corrected_detail = (await clients[0].get(f"/api/medical/laboratory/observations/{below_id}", headers=headers[0])).json()["observation"]
            assert corrected_detail["confirmation_state"] == "corrected"
            assert corrected_detail["comparison_outcome"] == "requires_confirmation"
            assert corrected_detail["original_measurement_text"] == "9.00"
            assert corrected_detail["current_measurement_text"] == "11 mmol/L"
            assert corrected_detail["evidence"][0]["original_measurement_text"] == "9.00"
            corrected_view = (await clients[0].get(f"/api/medical/records/{record_a}/understanding", headers=headers[0])).json()["understanding"]
            corrected_patient_value = next(item for item in corrected_view["laboratory_findings"] if item["observation_id"] == below_id)
            assert corrected_patient_value["recorded_value"] == "11 mmol/L"
            assert corrected_patient_value["assessment"] == "not_assessable"
            corrected_summary = (await clients[0].get(f"/api/medical/laboratory/records/{record_a}/summary", headers=headers[0])).json()["summary"]
            assert corrected_summary["corrected_observations"] == 1
            assert corrected_summary["below_supplied_range"] == 0

            document_id = first_report_detail.json()["source_document_id"]
            deleted = await clients[0].delete(f"/api/medical/documents/{document_id}", headers=headers[0])
            assert deleted.status_code == 202
            assert deleted.json() == {"status": "pending", "error_code": "projection_cleanup_pending"}
            assert app.state.medical_repository.pending_document_deletion(owners[0], document_id) is not None
            assert (await clients[0].get(f"/api/medical/laboratory/observations/{below_id}", headers=headers[0])).status_code == 404
            await clients[0].post("/api/auth/logout", headers=headers[0])
            assert (await clients[0].get("/api/medical/laboratory/records", headers=headers[0])).status_code == 401
        finally:
            for client in clients:
                await client.aclose()
