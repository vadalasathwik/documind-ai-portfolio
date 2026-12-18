"""Offline retrieval/routing evaluation; no model calls or runtime data are used."""

import json
import statistics
import sys
from pathlib import Path

from app.rag.chat import PreparedRag
from app.rag.routing import choose_adaptive_route
from app.rag.schemas import EvidenceResult, PlaygroundResponse, RetrievalTelemetry
from run_phase4_fixture_eval import DATASET as ORIGINAL, rank

HELDOUT = Path(__file__).with_name("phase42_heldout_complex.json")


def ranking_metrics(rows: list[tuple[list[str], list[str]]]) -> dict[str, float | int | None]:
    judged = [(found, relevant) for found, relevant in rows if relevant]
    if not judged:
        return {"judged_cases": 0, "recall_at_5": None, "mrr_at_5": None}
    recall, reciprocal = [], []
    for found, relevant in judged:
        relevant_set = set(relevant)
        top = found[:5]
        recall.append(len(set(top) & relevant_set) / len(relevant_set))
        place = next((index + 1 for index, value in enumerate(top) if value in relevant_set), 0)
        reciprocal.append(1 / place if place else 0)
    return {"judged_cases": len(judged), "recall_at_5": round(statistics.mean(recall), 3),
            "mrr_at_5": round(statistics.mean(reciprocal), 3)}


def main() -> None:
    original = json.loads(ORIGINAL.read_text())
    heldout = json.loads(HELDOUT.read_text())
    corpus = original["corpus"]
    rows = [(case, "simple" if case["category"] in {"direct_fact", "exact_identifier", "missing_evidence", "ambiguous", "scope_denial", "unsupported_claim", "distractor_resistance"} else "complex")
            for case in original["cases"] if case["category"] not in {"cancellation", "model_failure", "tool_failure", "budget_exhaustion"}]
    rows.extend((case, case["complexity"]) for case in heldout["cases"])
    outcomes: dict[str, list[tuple[list[str], list[str]]]] = {key: [] for key in ("standard", "agentic", "auto")}
    auto_routes: dict[str, list[tuple[str, str]]] = {"simple": [], "complex": []}
    for case, complexity in rows:
        scope = set(case.get("scope_ids", [doc["id"] for doc in corpus]))
        relevant = case.get("relevant_evidence", [])
        standard = rank(case, corpus, False)
        agentic = rank(case, corpus, True)
        indexed = {doc["id"]: doc for doc in corpus}
        initial_results = [EvidenceResult(citation_id=f"S{i}", chunk_id=f"{i:032x}", document_id=doc_id,
            filename=indexed[doc_id]["document"], source_label="synthetic fixture", content=indexed[doc_id]["text"],
            keyword_score=1.0, semantic_similarity=0.72 if doc_id in relevant else 0.0, included_in_context=True)
            for i, doc_id in enumerate([item for item in standard[:5] if item in scope], start=1)]
        telemetry = RetrievalTelemetry(strategy="hybrid", database_retrieval_duration_ms=0,
            candidate_chunk_count=len(initial_results), selected_chunk_count=len(initial_results), estimated_context_tokens=400)
        retrieval = PlaygroundResponse(query=case["question"], document_ids=list(scope), strategy="hybrid",
            results=initial_results, candidates=initial_results, telemetry=telemetry)
        initial = PreparedRag(case["question"], [], initial_results, retrieval, telemetry,
            not bool(set(standard[:5]) & set(relevant)), 0.0)
        decision = choose_adaptive_route(case["question"], list(scope), initial,
            context_limit=4096, reserved_output_tokens=1024, time_budget_seconds=180)
        auto = list(dict.fromkeys((agentic if decision.strategy == "agentic" and initial.insufficient_evidence else standard)))
        outcomes["standard"].append((standard, relevant))
        outcomes["agentic"].append((agentic, relevant))
        outcomes["auto"].append((auto, relevant))
        expected = case.get("expected_strategy")
        if expected:
            auto_routes[complexity].append((decision.strategy, expected))

    report = {"dataset": [original["dataset"], heldout["dataset"]], "original_case_count": len(original["cases"]),
        "heldout_case_count": len(heldout["cases"]), "operational_cases_excluded": 4,
        "answer_correctness": "not measured by offline lexical fixtures",
        "standard": ranking_metrics(outcomes["standard"]), "agentic_authored_reformulation": ranking_metrics(outcomes["agentic"]),
        "auto": ranking_metrics(outcomes["auto"]), "by_complexity": {}, "heldout_routing_accuracy": {}}
    for complexity in ("simple", "complex"):
        subset_start = 0
        selected = [case for case, level in rows if level == complexity]
        report["by_complexity"][complexity] = {}
        for mode in outcomes:
            mode_rows = []
            for case in selected:
                found = rank(case, corpus, mode == "agentic")
                mode_rows.append((found, case.get("relevant_evidence", [])))
            report["by_complexity"][complexity][mode] = ranking_metrics(mode_rows)
        routes = auto_routes[complexity]
        if routes:
            report["heldout_routing_accuracy"][complexity] = {"correct": sum(actual == expected for actual, expected in routes),
                "total": len(routes), "accuracy": round(sum(actual == expected for actual, expected in routes) / len(routes), 3),
                "routes": routes}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    main()
