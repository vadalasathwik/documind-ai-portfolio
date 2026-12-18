from __future__ import annotations

import uuid

import httpx
import pytest

from app.main import create_app
from runtime_test_helpers import make_test_settings
from app.medical.context_contracts import ContextUpdate


def _persist(repository, owner: str, record: str, *, analyte: str, value: str,
             report_date: str | None, unit: str = "mmol/L", source_date: str | None = None,
             category: str = "laboratory") -> tuple[str, str]:
    document_id, report_id, observation_id = (uuid.uuid4().hex for _ in range(3))
    report_text = (f"Report date: {source_date or report_date}. Specimen: synthetic-serum. Alternative specimen: synthetic-plasma. "
                   f"Method: method-x. Alternative method: method-y. Fasting: fasting. Alternative: non_fasting. "
                   f"Collected at {report_date or 'unknown'}T12:00:00+00:00. Conditions: synthetic condition A. "
                   f"Alternative condition: synthetic condition B. {analyte}: {value} {unit}.")
    repository.create_upload(owner_id=owner, record_id=record, document={
        "document_id": document_id, "original_filename": f"synthetic-{analyte}.txt", "file_type": "txt",
        "file_size": len(report_text), "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
        "storage_key": f"{owner}/{document_id}.txt",
    })
    repository.set_document_status(owner, document_id, "processing")
    report_evidence = []
    if source_date is not None or report_date is not None:
        report_evidence = [{
            "evidence_id": uuid.uuid4().hex, "original_extracted_text": report_text,
            "original_report_date_text": source_date or report_date,
            "extraction_method": "text_layer", "validation_state": "validated",
        }]
    report = {
        "report_id": report_id, "category_state": "present", "category": category,
        "report_date_state": "present" if report_date is not None else "missing",
        "report_date": report_date, "original_report_date_text": source_date or report_date,
        "title": f"Synthetic {analyte} report", "evidence": report_evidence,
    }
    values = {
        "analyte_name": analyte, "result_kind": "numeric", "result_state": "present",
        "measurement_text": f"{value} {unit}", "numeric_value": value, "qualitative_term": None,
        "unit_state": "present", "unit_text": unit, "range_state": "missing",
        "range_lower": None, "range_upper": None, "lower_inclusive": True, "upper_inclusive": True,
        "range_text": None, "range_unit_state": "missing", "range_unit_text": None,
        "reported_flag_label": None, "reported_flag_meaning": None,
        "comparison_outcome": "not_assessable", "comparison_reason_codes": [],
        "evidence_validation_state": "validated",
    }
    observation = {"observation_id": observation_id, "values": values, "evidence": [{
        "evidence_id": uuid.uuid4().hex, "original_extracted_text": report_text,
        "original_measurement_text": f"{value} {unit}", "original_unit_text": unit,
        "extraction_method": "text_layer", "validation_state": "validated",
    }]}
    assert repository.persist_extraction(owner, document_id, report, [observation])
    return report_id, observation_id


def _confirm_context(repository, owner: str, record_id: str, observation_id: str, report_date: str,
                     *, specimen: str = "synthetic-serum", method: str = "method-x", fasting: str = "fasting") -> None:
    observation = repository.observation(owner, observation_id)
    assert observation is not None
    report = repository.report(owner, observation["report_id"])
    assert report is not None
    evidence_id = report["observations"][0]["evidence"][0]["evidence_id"]
    quote = "Report date: " + report_date
    source = report["observations"][0]["evidence"][0]["original_extracted_text"]
    values = {
        "specimen": (specimen, "Specimen: " + specimen),
        "measurement_method": (method, "Method: " + method),
        "fasting_state": (fasting, "Fasting: fasting" if fasting == "fasting" else "Alternative: non_fasting"),
        "collected_at": (report_date + "T12:00:00+00:00", "Collected at " + report_date + "T12:00:00+00:00"),
        "documented_conditions": ("synthetic condition A", "Conditions: synthetic condition A"),
    }
    assert quote in source
    for context_key, (value, source_text) in values.items():
        result = repository.save_observation_context(
            owner, record_id, observation_id,
            ContextUpdate(context_key=context_key, state="present", value=value, origin="source_document",
                          evidence_id=evidence_id, source_text=source_text),
        )
        assert result is not None
        assert repository.confirm_observation_context(owner, observation_id, context_key) is not None


@pytest.mark.asyncio
async def test_history_timeline_trends_comparison_and_isolation(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            owners = []
            for index, client in enumerate(clients):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                registered = await client.post("/api/auth/register", headers=base, json={
                    "username": f"synthetic-history-owner-{index}", "password": uuid.uuid4().hex,
                })
                assert registered.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]})
                owners.append((await client.get("/api/auth/session", headers=headers[-1])).json()["user"]["id"])

            repository = app.state.medical_repository
            record_id, other_record = uuid.uuid4().hex, uuid.uuid4().hex
            old_report, old_observation = _persist(repository, owners[0], record_id, analyte="Fictional sodium", value="140.00", report_date="2026-01-02")
            new_report, new_observation = _persist(repository, owners[0], record_id, analyte="Fictional sodium", value="141.25", report_date="2026-02-02")
            incompatible_report, incompatible_id = _persist(repository, owners[0], record_id, analyte="Fictional sodium", value="141.25", report_date="2026-02-03", unit="mg/dL")
            unconfirmed_report, _ = _persist(repository, owners[0], record_id, analyte="Fictional sodium", value="142", report_date="2026-03-01")
            extreme_report, extreme_id = _persist(repository, owners[0], record_id, analyte="Fictional sodium", value="1E999999", report_date="2026-03-02")
            undated_report, _ = _persist(repository, owners[0], record_id, analyte="Fictional sodium", value="999", report_date="2026-13-40")
            imaging_report, _ = _persist(repository, owners[0], record_id, analyte="Fictional image measure", value="5", report_date="2026-03-04", category="imaging")
            foreign_record_report, _ = _persist(repository, owners[0], other_record, analyte="Fictional sodium", value="1", report_date="2026-03-01")
            foreign_owner_record = uuid.uuid4().hex
            foreign_owner_report, _ = _persist(repository, owners[1], foreign_owner_record, analyte="Fictional sodium", value="2", report_date="2026-03-02")
            repository.confirm_observation(owners[0], old_observation)
            repository.confirm_observation(owners[0], new_observation)
            repository.confirm_observation(owners[0], incompatible_id)
            repository.confirm_observation(owners[0], extreme_id)

            timeline_response = await clients[0].get(f"/api/medical/history/records/{record_id}/timeline", headers=headers[0])
            assert timeline_response.status_code == 200
            timeline = timeline_response.json()["timeline"]
            assert "owner_id" not in timeline
            assert "storage_key" not in str(timeline)
            assert [item["report_id"] for item in timeline["reports"][:2]] == [old_report, new_report]
            undated = next(item for item in timeline["reports"] if item["report_id"] == undated_report)
            assert undated["date_status"] == "unsupported" and undated["report_date"] is None
            assert timeline["reports"][0]["date_evidence"][0]["source_filename"].startswith("synthetic-")
            assert next(item for item in timeline["reports"] if item["report_id"] == imaging_report)["report_category"] == "imaging"

            trend_response = await clients[0].get(f"/api/medical/history/records/{record_id}/trends", headers=headers[0])
            assert trend_response.status_code == 200
            trend = trend_response.json()["trends"]
            sodium = next(item for item in trend["series"] if item["analyte_name"] == "Fictional sodium" and item["unit"] == "mmol/L")
            assert sodium["chartable"] is False
            assert sodium["measurement_context"] == "unknown"
            assert [point["value"] for point in sodium["points"]] == ["140.00", "141.25"]
            assert sodium["points"][1]["change_from_previous"] is None
            assert sodium["points"][0]["evidence"][0]["source_filename"].startswith("synthetic-")
            assert sodium["excluded_counts"]["requires_owner_confirmation"] == 1
            assert sodium["excluded_counts"]["unsupported_numeric_value"] == 1
            assert "Fictional image measure" not in trend["analytes"]

            comparison_response = await clients[0].get(
                f"/api/medical/history/records/{record_id}/compare",
                params={"report_id_a": new_report, "report_id_b": old_report}, headers=headers[0],
            )
            assert comparison_response.status_code == 200
            comparison = comparison_response.json()["comparison"]
            assert comparison["earlier_report"]["report_id"] == old_report
            sodium_delta = next(item for item in comparison["entries"] if item["analyte_name"] == "Fictional sodium")
            assert sodium_delta["status"] == "measurement_context_unavailable"
            assert sodium_delta["delta_later_minus_earlier"] is None
            incompatible = await clients[0].get(
                f"/api/medical/history/records/{record_id}/compare",
                params={"report_id_a": old_report, "report_id_b": incompatible_report}, headers=headers[0],
            )
            assert incompatible.status_code == 200
            incompatible_sodium = incompatible.json()["comparison"]["entries"][0]
            assert incompatible_sodium["status"] == "incompatible_units"
            assert incompatible_sodium["delta_later_minus_earlier"] is None
            unconfirmed_comparison = await clients[0].get(
                f"/api/medical/history/records/{record_id}/compare",
                params={"report_id_a": new_report, "report_id_b": unconfirmed_report}, headers=headers[0],
            )
            assert unconfirmed_comparison.status_code == 200
            assert unconfirmed_comparison.json()["comparison"]["entries"][0]["status"] == "requires_confirmation"
            imaging_comparison = await clients[0].get(
                f"/api/medical/history/records/{record_id}/compare",
                params={"report_id_a": old_report, "report_id_b": imaging_report}, headers=headers[0],
            )
            assert imaging_comparison.status_code == 422

            assert (await clients[1].get(f"/api/medical/history/records/{record_id}/timeline", headers=headers[1])).status_code == 404
            assert (await clients[1].get(f"/api/medical/history/records/{record_id}/trends", headers=headers[1])).status_code == 404
            cross_record = await clients[0].get(
                f"/api/medical/history/records/{record_id}/compare",
                params={"report_id_a": old_report, "report_id_b": foreign_record_report}, headers=headers[0],
            )
            assert cross_record.status_code == 404
            cross_owner = await clients[0].get(
                f"/api/medical/history/records/{record_id}/compare",
                params={"report_id_a": old_report, "report_id_b": foreign_owner_report}, headers=headers[0],
            )
            assert cross_owner.status_code == 404
            assert (await clients[0].get(f"/api/medical/history/records/{uuid.uuid4().hex}/timeline", headers=headers[0])).status_code == 404
            assert (await clients[0].get(f"/api/medical/history/records/{record_id}/compare", params={
                "report_id_a": old_report, "report_id_b": undated_report,
            }, headers=headers[0])).status_code == 422
            assert foreign_record_report
        finally:
            for client in clients:
                await client.aclose()


@pytest.mark.asyncio
async def test_confirmed_compatible_context_enables_descriptive_decimal_comparison(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic-compatible-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=base, json={
                "username": "synthetic-compatible-owner", "password": uuid.uuid4().hex,
            })
            headers = {**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]}
            owner = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            record = uuid.uuid4().hex
            old_report, old_observation = _persist(app.state.medical_repository, owner, record,
                analyte="Fictional sodium", value="0", report_date="2026-01-02")
            new_report, new_observation = _persist(app.state.medical_repository, owner, record,
                analyte="Fictional sodium", value="1.25", report_date="2026-02-02")
            repo = app.state.medical_repository
            repo.confirm_observation(owner, old_observation)
            repo.confirm_observation(owner, new_observation)
            _confirm_context(repo, owner, record, old_observation, "2026-01-02")
            _confirm_context(repo, owner, record, new_observation, "2026-02-02")
            result = await client.get(f"/api/medical/history/records/{record}/compare", params={
                "report_id_a": old_report, "report_id_b": new_report,
            }, headers=headers)
            assert result.status_code == 200
            entry = result.json()["comparison"]["entries"][0]
            assert entry["status"] == "compatible_measurement_context"
            assert entry["delta_later_minus_earlier"] == "1.25"
            assert entry["unit"] == "mmol/L"
            trends = await client.get(f"/api/medical/history/records/{record}/trends", headers=headers)
            series = next(item for item in trends.json()["trends"]["series"] if item["unit"] == "mmol/L")
            assert series["chartable"] is True
            assert series["measurement_context"] == "compatible"
            assert series["points"][1]["change_from_previous"] == "1.25"
            assert series["points"][1]["x_percent"] is not None
            assert all("percentage" not in point for point in series["points"])


@pytest.mark.asyncio
async def test_context_review_preserves_source_and_user_supplied_corrections_are_not_comparable(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic-context-review-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=base, json={
                "username": "synthetic-context-owner", "password": uuid.uuid4().hex,
            })
            headers = {**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]}
            owner = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            record = uuid.uuid4().hex
            report_id, observation_id = _persist(app.state.medical_repository, owner, record,
                analyte="Fictional sodium", value="140", report_date="2026-01-02")
            detail = await client.get(f"/api/medical/reports/{report_id}", headers=headers)
            observation = detail.json()["observations"][0]
            evidence_id = observation["evidence"][0]["evidence_id"]
            path = f"/api/medical/records/{record}/observations/{observation_id}/context/specimen"
            saved = await client.put(path, headers=headers, json={
                "context_key": "specimen", "state": "present", "value": "synthetic-serum",
                "origin": "source_document", "evidence_id": evidence_id, "source_text": "Specimen: synthetic-serum",
            })
            assert saved.status_code == 200
            assert saved.json()["context"]["confirmation_state"] == "unconfirmed"
            confirmed = await client.post(path + "/confirm", headers=headers)
            assert confirmed.status_code == 200
            assert confirmed.json()["context"]["confirmation_state"] == "confirmed"
            corrected = await client.put(path, headers=headers, json={
                "context_key": "specimen", "state": "present", "value": "user-described specimen",
                "origin": "user_supplied", "reason": "Synthetic correction",
            })
            assert corrected.status_code == 200
            data = corrected.json()["context"]
            assert data["original_value"] == "synthetic-serum"
            assert data["original_evidence_id"] == evidence_id
            assert data["current_origin"] == "user_supplied"
            assert data["confirmation_state"] == "unconfirmed"
            assert (await client.post(path + "/confirm", headers=headers)).status_code == 200
            assert (await client.get(f"/api/medical/reports/{report_id}", headers=headers)).status_code == 200
            bad_evidence = await client.put(
                f"/api/medical/records/{uuid.uuid4().hex}/observations/{observation_id}/context/specimen",
                headers=headers, json={"context_key": "specimen", "state": "present", "value": "serum",
                    "origin": "source_document", "evidence_id": evidence_id, "source_text": "Specimen: synthetic-serum"},
            )
            assert bad_evidence.status_code == 404
            assert (await client.get(f"/api/medical/reports/{report_id}", headers=headers)).json()["observations"][0]["measurement_context"][0]["original_value"] == "synthetic-serum"


@pytest.mark.asyncio
async def test_different_explicit_fasting_context_withholds_decimal_difference(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic-context-mismatch-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registered = await client.post("/api/auth/register", headers=base, json={
                "username": "synthetic-context-mismatch-owner", "password": uuid.uuid4().hex,
            })
            headers = {**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]}
            owner = (await client.get("/api/auth/session", headers=headers)).json()["user"]["id"]
            record = uuid.uuid4().hex
            earlier_report, earlier_observation = _persist(app.state.medical_repository, owner, record,
                analyte="Fictional sodium", value="10", report_date="2026-01-02")
            later_report, later_observation = _persist(app.state.medical_repository, owner, record,
                analyte="Fictional sodium", value="15", report_date="2026-02-02")
            repo = app.state.medical_repository
            repo.confirm_observation(owner, earlier_observation)
            repo.confirm_observation(owner, later_observation)
            _confirm_context(repo, owner, record, earlier_observation, "2026-01-02", fasting="fasting")
            _confirm_context(repo, owner, record, later_observation, "2026-02-02", fasting="non_fasting")
            response = await client.get(f"/api/medical/history/records/{record}/compare", params={
                "report_id_a": earlier_report, "report_id_b": later_report,
            }, headers=headers)
            assert response.status_code == 200
            entry = response.json()["comparison"]["entries"][0]
            assert entry["status"] == "incompatible_measurement_context"
            assert "fasting_state_mismatch" in entry["compatibility_reasons"]
            assert entry["delta_later_minus_earlier"] is None
