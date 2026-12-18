"""Scoped semantic, keyword, and reciprocal-rank-fusion retrieval."""

import hashlib
import re
import time
from typing import Any

from ..config import Settings
from ..documents.errors import DocumentError
from ..documents.repository import DocumentRepository
from .embeddings import OllamaEmbeddingProvider
from .errors import RagError
from .repository import RagRepository
from .database import current_owner_id
from ..errors import ExecutionBudgetExceeded
from ..agent_runtime.contracts import OperationalActivity, OperationalActivityPayload
from ..agent_runtime.runtime import current_execution_context
from .schemas import RetrievalStrategy

DOCUMENT_ID = re.compile(r"^[0-9a-f]{32}$")


class RetrievalService:
    def __init__(self, settings: Settings, documents: DocumentRepository, repository: RagRepository, embeddings: OllamaEmbeddingProvider, model_version_id: int) -> None:
        self.settings, self.documents, self.repository = settings, documents, repository
        self.embeddings, self.model_version_id = embeddings, model_version_id

    def validate_scope(self, document_ids: list[str]) -> list[str]:
        owner_id = current_owner_id.get()
        if owner_id is None:
            raise RagError("authentication_required", "Sign in before accessing documents.", 401)
        selected = list(dict.fromkeys(document_ids))
        if not selected or len(selected) != len(document_ids) or any(not DOCUMENT_ID.fullmatch(item) for item in selected):
            raise RagError("invalid_document_scope", "Choose one or more valid, distinct document IDs.", 422)
        context = current_execution_context.get()
        if context is not None and (owner_id != context.owner_id or not set(selected).issubset(set(context.authorized_source_scope))):
            raise RagError("document_scope_violation", "The workflow cannot access documents outside this request's authorized scope.", 403)
        for document_id in selected:
            doc = self.documents.get_document(owner_id, document_id)
            if doc is None:
                raise RagError("document_not_found", "A selected document is no longer available.", 404)
            if doc.processing_status != "ready":
                raise RagError("document_not_ready", "Wait for each selected document to finish extraction.", 409)
        return selected

    async def retrieve(self, query: str, document_ids: list[str], strategy: RetrievalStrategy, top_k: int) -> dict[str, Any]:
        if not query.strip() or len(query) > 512:
            raise RagError("invalid_query", "Search queries must contain 1 to 512 characters.", 422)
        selected = self.validate_scope(document_ids)
        context = current_execution_context.get()
        if context is not None:
            context.usage.retrieval_operations += 1
            if context.usage.retrieval_operations > context.budget.max_retrieval_operations:
                raise ExecutionBudgetExceeded
            context.usage.retrieval_rounds += 1
            if context.usage.retrieval_rounds > context.budget.max_retrieval_rounds:
                raise ExecutionBudgetExceeded
            context.events.put_nowait(OperationalActivity(
                request_id=context.request_id,
                data=OperationalActivityPayload(node="retrieval", status="started", detail=f"Searching selected sources with {strategy} retrieval."),
            ))
        if not await self.repository.ready_documents(selected):
            raise RagError("document_not_indexed", "Index all selected documents before searching.", 409)
        started = time.perf_counter()
        query_embedding_ms: int | None = None
        semantic: list[dict[str, Any]] = []
        keyword: list[dict[str, Any]] = []
        if strategy in {"semantic", "hybrid"}:
            current = await self.repository.ready_model_for_documents(selected, self.model_version_id)
            if not current:
                raise RagError("index_model_stale", "One or more selected documents need reindexing with the current embedding model.", 409)
            embed_started = time.perf_counter()
            vectors = await self.embeddings.embed_batch([query], "search_query")
            query_embedding_ms = round((time.perf_counter() - embed_started) * 1000)
            semantic = await self.repository.semantic_search(selected, self.model_version_id, vectors[0], self.settings.semantic_candidates)
            semantic = [item for item in semantic if (item["semantic_similarity"] or -1) >= self.settings.semantic_min_similarity]
        if strategy in {"keyword", "hybrid"}:
            keyword = await self.repository.keyword_search(selected, query, self.settings.keyword_candidates)

        candidates = self._rank(semantic, keyword, strategy)
        selected_results = candidates[:top_k]
        for index, item in enumerate(selected_results, start=1):
            item["hybrid_rank"] = index
        selected_candidates = {item["chunk_id"] for item in selected_results}
        for item in candidates:
            item["included_in_context"] = item["chunk_id"] in selected_candidates
        elapsed = round((time.perf_counter() - started) * 1000)
        if context is not None:
            context.events.put_nowait(OperationalActivity(
                request_id=context.request_id,
                data=OperationalActivityPayload(node="retrieval", status="completed", detail=f"Retrieved {len(selected_results)} result(s) from the authorized scope."),
            ))
        return {
            "query": query,
            "document_ids": selected,
            "strategy": strategy,
            "results": selected_results,
            "candidates": candidates,
            "candidate_count": len(candidates),
            "query_embedding_duration_ms": query_embedding_ms,
            "database_retrieval_duration_ms": max(0, elapsed - (query_embedding_ms or 0)),
        }

    def attach_filenames(self, result: dict[str, Any]) -> dict[str, Any]:
        filenames: dict[str, str] = {}
        for document_id in result["document_ids"]:
            owner_id = current_owner_id.get()
            if owner_id is None:
                raise RagError("authentication_required", "Sign in before accessing documents.", 401)
            doc = self.documents.get_document(owner_id, document_id)
            if doc is None:
                raise RagError("document_not_found", "A selected document is no longer available.", 404)
            filenames[document_id] = doc.original_filename
        for item in result["candidates"]:
            item["filename"] = filenames[item["document_id"]]
            item["citation_id"] = ""
        for index, item in enumerate(result["results"], start=1):
            item["citation_id"] = f"S{index}"
        return result

    def _rank(self, semantic: list[dict[str, Any]], keyword: list[dict[str, Any]], strategy: RetrievalStrategy) -> list[dict[str, Any]]:
        by_id: dict[str, dict[str, Any]] = {}
        for row in semantic:
            by_id[row["chunk_id"]] = {**row, "_rrf": 0.0}
        for row in keyword:
            current = by_id.setdefault(row["chunk_id"], {**row, "_rrf": 0.0})
            current.update({key: row[key] for key in ("keyword_rank", "keyword_score") if key in row})
            for key in ("page_number", "section_heading", "source_label", "content", "document_id"):
                if key in row:
                    current.setdefault(key, row[key])

        if strategy == "semantic":
            ranked = sorted((item for item in by_id.values() if item.get("semantic_rank")), key=lambda item: item["semantic_rank"])
            for index, item in enumerate(ranked, start=1): item["hybrid_rank"] = index
        elif strategy == "keyword":
            ranked = sorted((item for item in by_id.values() if item.get("keyword_rank")), key=lambda item: item["keyword_rank"])
            for index, item in enumerate(ranked, start=1): item["hybrid_rank"] = index
        else:
            for item in by_id.values():
                if item.get("semantic_rank"):
                    item["_rrf"] += 1 / (self.settings.retrieval_rrf_k + item["semantic_rank"])
                if item.get("keyword_rank"):
                    item["_rrf"] += 1 / (self.settings.retrieval_rrf_k + item["keyword_rank"])
            ranked = sorted(by_id.values(), key=lambda item: (item["_rrf"], item.get("semantic_similarity") or -1, item.get("keyword_score") or 0), reverse=True)
            ranked = self._dedupe(ranked)
            for index, item in enumerate(ranked, start=1): item["hybrid_rank"] = index
        if strategy != "hybrid":
            ranked = self._dedupe(ranked)
        return [{key: value for key, value in item.items() if key != "_rrf"} for item in ranked]

    @staticmethod
    def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        hashes: set[str] = set()
        for item in rows:
            text = " ".join(item["content"].casefold().split())
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if digest in hashes:
                continue
            # Keep adjacent chunk overlap from consuming multiple evidence slots.
            if any(text in " ".join(previous["content"].casefold().split()) or " ".join(previous["content"].casefold().split()) in text for previous in kept if min(len(text), len(previous["content"])) > 160):
                continue
            hashes.add(digest)
            kept.append(item)
        return kept
