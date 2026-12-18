"""Structural checks for the authored synthetic Medical answer-quality corpus."""

import json
from pathlib import Path


def test_medical_rag_quality_corpus_has_24_authored_synthetic_cases() -> None:
    path = Path(__file__).parents[1] / "evals" / "medical_rag_quality_cases.json"
    dataset = json.loads(path.read_text(encoding="utf-8"))
    cases = dataset["cases"]
    documents = {item["id"]: item for item in dataset["documents"]}
    assert "Invented documents" in dataset["notice"]
    assert 20 <= len(cases) <= 30
    assert len({item["id"] for item in cases}) == len(cases)
    assert all(item["question"].strip() and item["expected_behavior"] for item in cases)
    assert all(source_id in documents for item in cases for source_id in item["expected_evidence"])

    categories = {item["category"] for item in cases}
    assert {
        "exact_lab_value", "units", "reference_range", "above_range", "below_range",
        "multiple_investigations", "multiple_reports", "historical_comparison",
        "prescription_confirmed", "prescription_unconfirmed", "conflicting_evidence",
        "insufficient_evidence", "unsupported_diagnosis", "unsupported_treatment",
        "citation_correctness", "follow_up_context", "deleted_source_exclusion",
        "context_epoch", "prompt_injection", "owner_scope",
    }.issubset(categories)

    # The foreign-owner and deleted-source fixtures are deliberately excluded
    # from every case's authorized evidence set.
    assert "other-owner" not in {source for case in cases for source in case["expected_evidence"]}
    assert "lab-deleted" not in {source for case in cases for source in case["expected_evidence"]}
