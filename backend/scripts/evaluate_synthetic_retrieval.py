"""Run a local Ollama embedding evaluation over synthetic passages only."""

import asyncio
import json
import math
import re
import statistics
import time
from pathlib import Path

from app.config import get_settings
from app.rag.embeddings import OllamaEmbeddingProvider

CASES = Path(__file__).parents[1] / "evals" / "synthetic_rag_cases.json"


def cosine(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norms = math.sqrt(sum(x * x for x in left)) * math.sqrt(sum(x * x for x in right))
    return dot / norms if norms else 0.0


def terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9][a-z0-9._-]*", text.lower()))


async def main() -> None:
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    settings = get_settings()
    if settings.runtime_environment != "testing" or settings.rag_enabled:
        raise RuntimeError("Synthetic retrieval evaluation requires APP_RUNTIME_ENV=testing and RAG_ENABLED=false")
    provider = OllamaEmbeddingProvider(settings)
    try:
        model, digest = await provider.model_identity()
        texts = [item[field] for item in cases for field in ("relevant", "distractor")]
        queries = [item["question"] for item in cases]
        started = time.perf_counter()
        passage_vectors = [vector for start in range(0, len(texts), settings.embedding_batch_size) for vector in await provider.embed_batch(texts[start:start + settings.embedding_batch_size], "search_document")]
        query_vectors = [vector for start in range(0, len(queries), settings.embedding_batch_size) for vector in await provider.embed_batch(queries[start:start + settings.embedding_batch_size], "search_query")]
        embed_ms = round((time.perf_counter() - started) * 1000)
    finally:
        await provider.close()

    reports: dict[str, list[tuple[float, float, float]]] = {"semantic": [], "keyword": [], "hybrid": []}
    for index, case in enumerate(cases):
        qterms = terms(case["question"])
        candidate_texts = [case["relevant"], case["distractor"]]
        semantic = [cosine(query_vectors[index], passage_vectors[index * 2 + offset]) for offset in range(2)]
        lexical = [len(qterms & terms(text)) / max(1, len(qterms)) for text in candidate_texts]
        semantic_order = sorted(range(2), key=lambda i: semantic[i], reverse=True)
        keyword_order = sorted(range(2), key=lambda i: lexical[i], reverse=True)
        fused = [sum(1 / (60 + order.index(i) + 1) for order in (semantic_order, keyword_order)) for i in range(2)]
        for name, order in (("semantic", semantic_order), ("keyword", keyword_order), ("hybrid", sorted(range(2), key=lambda i: fused[i], reverse=True))):
            rank = order.index(0) + 1
            reports[name].append((1.0 if rank == 1 else 0.0, 1 / rank, float(rank == 1)))

    print(f"Synthetic cases: {len(cases)}")
    print(f"Embedding model: {model} ({digest[:12]}…)")
    print(f"Synthetic query+passage embedding latency: {embed_ms} ms ({statistics.mean([embed_ms / len(cases)]):.1f} ms/query pair average)")
    for name, rows in reports.items():
        print(f"{name}: Recall@1={statistics.mean(row[0] for row in rows):.3f} Precision@1={statistics.mean(row[2] for row in rows):.3f} MRR={statistics.mean(row[1] for row in rows):.3f}")
    print("Evaluation is a two-passage synthetic smoke benchmark; it is not a production corpus quality claim.")


if __name__ == "__main__":
    asyncio.run(main())
