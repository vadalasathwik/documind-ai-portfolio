"""Offline lexical comparison of fixed Standard and bounded reformulation fixtures."""

import json
import re
from pathlib import Path

DATASET = Path(__file__).with_name("phase4_agentic_cases.json")


def tokens(value: str) -> set[str]:
    return {item for item in re.findall(r"[a-z0-9-]+", value.casefold()) if len(item) > 2}


def rank(case: dict, corpus: list[dict], agentic: bool) -> list[str]:
    query = case["question"]
    if agentic:
        query += " " + " ".join(case.get("reformulations", []))
    terms = tokens(query)
    selected = set(case.get("scope_ids", [row["id"] for row in corpus]))
    scored = []
    for row in corpus:
        if row["id"] not in selected:
            continue
        body = tokens(row["document"] + " " + row["text"])
        score = len(terms & body) / max(1, len(terms))
        if score:
            scored.append((score, row["id"]))
    return [row_id for _, row_id in sorted(scored, reverse=True)]


def metrics(cases: list[dict], corpus: list[dict], agentic: bool) -> dict[str, float | int]:
    judged = [case for case in cases if case.get("relevant_evidence")]
    recall, reciprocal = [], []
    for case in judged:
        ranked = rank(case, corpus, agentic)[:5]
        relevant = set(case["relevant_evidence"])
        recall.append(len(set(ranked) & relevant) / len(relevant))
        first = next((index + 1 for index, item in enumerate(ranked) if item in relevant), 0)
        reciprocal.append(1 / first if first else 0)
    no_answer = [case for case in cases if case.get("insufficient")]
    false_evidence = sum(bool(rank(case, corpus, agentic)) for case in no_answer)
    return {"judged_cases": len(judged), "recall_at_5": round(sum(recall) / len(recall), 3),
            "mrr_at_5": round(sum(reciprocal) / len(reciprocal), 3),
            "no_answer_cases": len(no_answer), "no_answer_false_retrievals": false_evidence}


def main() -> None:
    dataset = json.loads(DATASET.read_text())
    print(f"Dataset: {dataset['dataset']} (invented fixture corpus only)")
    print(f"Cases: {len(dataset['cases'])}; distractor documents: {len(dataset['corpus'])}")
    print("Standard:", json.dumps(metrics(dataset["cases"], dataset["corpus"], False)))
    print("Agentic with authored reformulations:", json.dumps(metrics(dataset["cases"], dataset["corpus"], True)))
    print("Answer correctness, citation validity, semantic support, latency, model calls, and memory: NOT MEASURED by this lexical fixture runner.")


if __name__ == "__main__":
    main()
