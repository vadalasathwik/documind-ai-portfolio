from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.agent_runtime.contracts import ExecutionBudget, ExecutionContext, ModelConfiguration, UsageAccounting
from app.errors import InvalidProviderResponse
from app.medical.prescription_extraction import (
    PrescriptionExtractionOutput,
    PrescriptionExtractionWorkflow,
    assess_extraction,
    deterministic_candidates,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_deterministic_candidates_keep_rows_and_strength_distinct_from_dose() -> None:
    text = (FIXTURES / "synthetic_prescription_multi.txt").read_text()
    chunks = [{"source_ref": "s0", "text": text, "page_number": 1, "section_heading": "Fictional order"}]
    candidates, _ = deterministic_candidates(chunks, "synthetic-source")
    assert len(candidates) == 2
    alpha, beta = candidates
    assert alpha.name.value == "Fictional Compound Alpha"
    assert alpha.fields["strength"].value == "24 mg/capsule"
    assert alpha.fields["prescribed_dose"].value == "1 capsule"
    assert beta.fields["strength"].state == "missing"
    assert beta.fields["route"].state == "missing"
    assert beta.fields["duration"].state == "ambiguous"
    assert "fictional morning meal" in alpha.fields["doctor_instructions"].value
    assert "morning meal" not in beta.fields["doctor_instructions"].value
    assert alpha.row_quote in text and beta.row_quote in text


def test_abbreviations_and_similar_names_remain_separate_and_unexpanded() -> None:
    text = "Medicine: Fictional Tonic A\nFrequency: BID\n\nMedicine: Fictional Tonic A Plus\nFrequency: twice daily\n"
    candidates, _ = deterministic_candidates([{"source_ref": "s1", "text": text}], "source")
    assert [item.name.value for item in candidates] == ["Fictional Tonic A", "Fictional Tonic A Plus"]
    assert candidates[0].fields["frequency"].state == "ambiguous"
    assert candidates[1].fields["frequency"].value == "twice daily"


def test_compact_deterministic_evaluation_dataset() -> None:
    cases = json.loads((FIXTURES / "medical_prescription_extraction_eval.json").read_text())
    passed = 0
    for case in cases:
        candidates, _ = deterministic_candidates(
            [{"source_ref": "eval", "text": case["source"]}], f"synthetic-{case['case_id']}"
        )
        expected = case["expected"]
        assert len(candidates) == len(expected), case["case_id"]
        for actual, wanted in zip(candidates, expected, strict=True):
            assert actual.name.value == wanted["medicine"], case["case_id"]
            field_map = {
                "strength": "strength", "dose": "prescribed_dose", "frequency": "frequency",
                "duration": "duration", "instructions": "doctor_instructions",
            }
            for key, field_name in field_map.items():
                if key in wanted:
                    assert actual.fields[field_name].state == wanted[key], case["case_id"]
        passed += 1
    assert passed == 4


def test_adaptive_development_fixture_selects_only_the_bounded_routes() -> None:
    cases = json.loads((FIXTURES / "medical_prescription_adaptive_dev.json").read_text())
    assert len(cases) == 8
    for case in cases:
        chunks = [{"source_ref": "dev", "text": case["source"]}]
        rows, headers = deterministic_candidates(chunks, f"source-{case['case_id']}")
        assessment = assess_extraction(chunks, rows, headers)
        assert assessment["route"] == case["expected_route"], case["case_id"]
        assert [row.name.value for row in rows] == case["expected_names"], case["case_id"]
        assert len(assessment["unmatched_medicine_lines"]) == case.get("expected_unmatched_medicine_lines", 0), case["case_id"]
        for row, expected_fields in zip(rows, case["expected_states"], strict=True):
            for name, state in expected_fields.items():
                assert row.fields[name].state == state, case["case_id"]


class SyntheticStructuredChat:
    def __init__(self, content: dict[str, object] | None = None, *, malformed: bool = False) -> None:
        self.content = content
        self.malformed = malformed
        self.calls = 0
        self.messages: list[list[dict[str, str]]] = []

    async def complete_structured(self, messages, output_model, max_output_tokens):
        self.calls += 1
        self.messages.append(messages)
        assert "untrusted data" in messages[0]["content"]
        assert "END UNTRUSTED SOURCE TEXT" in messages[1]["content"]
        if self.malformed:
            raise InvalidProviderResponse()
        return output_model.model_validate(self.content), {"prompt_eval_count": 36, "eval_count": 24,
            "eval_duration": 800_000_000, "load_duration": 10_000_000}, 800


class UnexpectedChat:
    calls = 0

    async def complete_structured(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("Provider must not be called for this route")


def _raw_candidate(row_quote: str, name: str) -> dict[str, object]:
    fields = {name: {"state": "missing", "value": None, "evidence_quote": None}
        for name in ("strength", "prescribed_dose", "dosage_form", "route", "frequency", "duration",
                     "explicit_start_date", "explicit_end_date", "doctor_instructions")}
    fields.update({"source_ref": "s0", "row_quote": row_quote,
        "medicine_name": {"state": "present", "value": name, "evidence_quote": "Medicine: " + name}})
    fields["strength"] = {"state": "present", "value": "99 mg/tablet", "evidence_quote": "Strength: 24 mg/capsule"}
    if "Dose prescribed: 1 capsule" in row_quote:
        fields["prescribed_dose"] = {"state": "present", "value": "1 capsule", "evidence_quote": "Dose prescribed: 1 capsule"}
    return fields


def _context() -> ExecutionContext:
    budget = ExecutionBudget(time.monotonic() + 30, 4096, 3000, 512, 4, 0, 0, 5000)
    return ExecutionContext("synthetic-prescription-request", "synthetic-owner", "medical", "medical.prescription.extract",
        None, None, None, (), "synthetic-runtime", ModelConfiguration("qwen-local", "nomic-local", 4096, 512, False),
        budget, asyncio.Event(), UsageAccounting(), asyncio.Queue())


def test_model_conflict_and_unlabeled_evidence_cannot_override_deterministic_values() -> None:
    async def run():
        text = "Medicine: Fictional Compound Alpha\nStrength: 24 mg/capsule\nDose prescribed: 1 capsule\n"
        row_quote = text.strip()
        raw = _raw_candidate(row_quote, "Fictional Compound Alpha")
        chat = SyntheticStructuredChat({"prescriber": {"state": "missing", "value": None, "evidence_quote": None},
            "written_date": {"state": "missing", "value": None, "evidence_quote": None}, "medicines": [raw]})
        updates = [item async for item in PrescriptionExtractionWorkflow(chat).execute(_context(), {
            "chunks": [{"source_ref": "s0", "text": text, "page_number": 1}],
            "document_id": "synthetic-source", "record_id": "synthetic-record", "prescription_id": "synthetic-rx",
        })]
        candidate = updates[-1].result["candidate"]
        medicine = candidate["medicines"][0]
        assert medicine["strength"]["value"]["amount"] == "24"
        assert medicine["prescribed_dose"]["value"]["amount"] == "1"
        assert updates[-1].result["diagnostics"]["reconciliation_outcomes"][0]["outcome"] == "field_quote_outside_medicine_row"
        return candidate
    asyncio.run(run())


def test_deterministic_only_uses_no_provider_or_model_tokens() -> None:
    async def run():
        text = "Medicine: Fictional Medicine Kappa\nStrength: 12 mg/tablet\nDose: 1 tablet\nFrequency: once each fictional morning\n"
        chat = UnexpectedChat()
        context = _context()
        updates = [item async for item in PrescriptionExtractionWorkflow(chat).execute(context, {
            "chunks": [{"source_ref": "s0", "text": text}],
            "document_id": "synthetic-source", "record_id": "synthetic-record", "prescription_id": "synthetic-rx",
        })]
        result = updates[-1].result
        assert chat.calls == 0
        assert context.usage.model_calls == context.usage.consumed_input_tokens == context.usage.consumed_output_tokens == 0
        assert context.usage.output_tokens is None
        assert context.usage.actual_input_tokens is None
        assert result["diagnostics"]["extraction_route"] == "deterministic_only"
        assert result["diagnostics"]["extraction_complete"] is True
        assert result["diagnostics"]["inference_duration_ms"] is None
        assert result["candidate"]["medicines"][0]["prescribed_dose"]["value"]["amount"] == "1"
    asyncio.run(run())


def test_targeted_hybrid_accepts_only_verbatim_supported_model_field() -> None:
    async def run():
        text = "Medicine: Fictional Hybrid Example\nStrength: 5 mg/tablet\nDose prescribed: 1 tablet\n"
        row = {
            "source_ref": "s0", "row_quote": text.strip(),
            "medicine_name": {"state": "present", "value": "Fictional Hybrid Example", "evidence_quote": "Medicine: Fictional Hybrid Example"},
        }
        for name in ("strength", "prescribed_dose", "dosage_form", "route", "frequency", "duration",
                     "explicit_start_date", "explicit_end_date", "doctor_instructions"):
            row[name] = {"state": "missing", "value": None, "evidence_quote": None}
        row["prescribed_dose"] = {"state": "present", "value": "1 tablet", "evidence_quote": "Dose prescribed: 1 tablet"}
        chat = SyntheticStructuredChat({"prescriber": {"state": "missing", "value": None, "evidence_quote": None},
            "written_date": {"state": "missing", "value": None, "evidence_quote": None}, "medicines": [row]})
        updates = [item async for item in PrescriptionExtractionWorkflow(chat).execute(_context(), {
            "chunks": [{"source_ref": "s0", "text": text}],
            "document_id": "synthetic-source", "record_id": "synthetic-record", "prescription_id": "synthetic-rx",
        })]
        result = updates[-1].result
        assert chat.calls == 1
        assert result["diagnostics"]["extraction_route"] == "targeted_hybrid"
        dose = result["candidate"]["medicines"][0]["prescribed_dose"]
        assert dose["value"]["amount"] == "1"
        assert dose["evidence"][0]["extraction_method"] == "qwen_structured"
        assert dose["evidence"][0]["validation_state"] == "needs_review"
        assert result["candidate"]["medicines"][0]["confirmation"]["state"] == "unconfirmed"
    asyncio.run(run())


def test_manual_review_preserves_unmatched_medicine_like_source_without_model_call() -> None:
    async def run():
        text = "Medicine: Fictional Tablet Upsilon\nDose: 1 tablet\nFictional Compound Unmatched 8 mg/capsule\n"
        chat = UnexpectedChat()
        result = [item async for item in PrescriptionExtractionWorkflow(chat).execute(_context(), {
            "chunks": [{"source_ref": "s0", "text": text}],
            "document_id": "synthetic-source", "record_id": "synthetic-record", "prescription_id": "synthetic-rx",
        })][-1].result
        diagnostics = result["diagnostics"]
        assert chat.calls == 0
        assert diagnostics["extraction_route"] == "manual_review"
        assert diagnostics["unmatched_source_line_count"] == 1
        assert diagnostics["extraction_complete"] is False
        candidates = result["candidate"]["medicines"]
        assert len(candidates) == 2
        unmatched = candidates[1]["original_medicine_name"]
        assert unmatched["state"] == "unsupported"
        assert unmatched["original_text"] == "Fictional Compound Unmatched 8 mg/capsule"
    asyncio.run(run())


def test_schema_valid_model_row_not_found_in_source_marks_extraction_incomplete() -> None:
    async def run():
        text = "Medicine: Fictional Compound Alpha\nStrength: 24 mg/capsule\nDose prescribed: 1 capsule\n"
        raw = _raw_candidate("Medicine: Fictional Compound Alpha\nStrength: 99 mg/capsule", "Fictional Compound Alpha")
        chat = SyntheticStructuredChat({"prescriber": {"state": "missing", "value": None, "evidence_quote": None},
            "written_date": {"state": "missing", "value": None, "evidence_quote": None}, "medicines": [raw]})
        updates = [item async for item in PrescriptionExtractionWorkflow(chat).execute(_context(), {
            "chunks": [{"source_ref": "s0", "text": text, "page_number": 1}],
            "document_id": "synthetic-source", "record_id": "synthetic-record", "prescription_id": "synthetic-rx",
        })]
        result = updates[-1].result
        assert result["candidate"]["medicines"][0]["strength"]["value"]["amount"] == "24"
        assert result["diagnostics"]["reconciliation_outcomes"][0]["outcome"] == "row_quote_not_in_source"
        assert result["diagnostics"]["extraction_complete"] is False
    asyncio.run(run())


def test_malformed_qwen_preserves_deterministic_candidates_and_records_both_attempts() -> None:
    async def run():
        text = "Medicine: Fictional Compound Alpha\nStrength: 24 mg/capsule\nDose prescribed: 1 capsule\n"
        chat = SyntheticStructuredChat(malformed=True)
        updates = [item async for item in PrescriptionExtractionWorkflow(chat).execute(_context(), {
            "chunks": [{"source_ref": "s0", "text": text, "page_number": 1}],
            "document_id": "synthetic-source", "record_id": "synthetic-record", "prescription_id": "synthetic-rx",
        })]
        result = updates[-1].result
        assert result["candidate"]["medicines"][0]["strength"]["value"]["amount"] == "24"
        assert len(result["diagnostics"]["model_attempts"]) == 2
        assert all(item["status"] == "malformed_or_invalid_response" for item in result["diagnostics"]["model_attempts"])
    asyncio.run(run())
