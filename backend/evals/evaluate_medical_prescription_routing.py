"""Evaluate bounded route selection against separate synthetic dev/held-out fixtures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.medical.prescription_extraction import assess_extraction, deterministic_candidates

ROOT = Path(__file__).parent
DEV = ROOT.parent / "tests" / "fixtures" / "medical_prescription_adaptive_dev.json"
HOLDOUT = ROOT / "medical_prescription_adaptive_holdout.json"


def evaluate(path: Path, split: str) -> dict[str, Any]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    rows_expected = rows_found = field_expected = field_states_matched = 0
    calls_expected = 0
    for case in cases:
        chunks = [{"source_ref": "synthetic", "text": case["source"], "page_number": 1}]
        rows, header = deterministic_candidates(chunks, f"synthetic-{case['case_id']}")
        assessment = assess_extraction(chunks, rows, header)
        names = [row.name.value for row in rows]
        expected_names = case["expected_names"]
        field_count = state_matches = 0
        for row, expected in zip(rows, case["expected_states"], strict=True):
            for field_name, expected_state in expected.items():
                field_count += 1
                state_matches += row.name.state == expected_state if field_name == "medicine_name" else row.fields[field_name].state == expected_state
        expected_unmatched = case.get("expected_unmatched_medicine_lines", 0)
        passed = (
            assessment["route"] == case["expected_route"]
            and names == expected_names
            and state_matches == field_count
            and len(assessment["unmatched_medicine_lines"]) == expected_unmatched
        )
        results.append({
            "case_id": case["case_id"],
            "pass": passed,
            "expected_route": case["expected_route"],
            "selected_route": assessment["route"],
            "expected_rows": len(expected_names),
            "recognized_rows": len(rows),
            "unmatched_medicine_lines": len(assessment["unmatched_medicine_lines"]),
            "expected_unmatched_medicine_lines": expected_unmatched,
            "fields_checked": field_count,
            "field_states_matched": state_matches,
            "route_reason_codes": assessment["reason_codes"],
        })
        rows_expected += len(expected_names)
        rows_found += sum(1 for actual, expected in zip(names, expected_names) if actual == expected)
        field_expected += field_count
        field_states_matched += state_matches
        calls_expected += len(assessment["target_source_refs"])
    return {
        "split": split,
        "case_count": len(cases),
        "passed_cases": sum(item["pass"] for item in results),
        "row_recovery": {"found": rows_found, "expected": rows_expected},
        "field_state_matches": {"matched": field_states_matched, "checked": field_expected},
        "route_plan": {"targeted_source_count": calls_expected,
                       "deterministic_or_manual_source_count": len(cases) - calls_expected},
        "results": results,
    }


if __name__ == "__main__":
    print(json.dumps({"development": evaluate(DEV, "development"),
                      "held_out": evaluate(HOLDOUT, "held_out")}, indent=2))
