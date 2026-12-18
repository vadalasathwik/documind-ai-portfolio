"""Parameterized PostgreSQL repository for indexing and hybrid retrieval."""

import hashlib
import uuid
from typing import Any

from psycopg.types.json import Jsonb

from .database import RagDatabase
from .errors import RagError


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(format(value, ".9g") for value in vector) + "]"


class RagRepository:
    def __init__(self, database: RagDatabase) -> None:
        self.database = database

    async def ensure_model_version(self, model: str, digest: str, context_tokens: int) -> int:
        async with await self.database.connect() as conn:
            cursor = await conn.execute(
                """INSERT INTO embedding_model_versions(model_name,model_digest,dimensions,context_tokens)
                VALUES (%s,%s,768,%s) ON CONFLICT(model_name,model_digest,dimensions)
                DO UPDATE SET context_tokens=EXCLUDED.context_tokens RETURNING id""",
                (model, digest, context_tokens),
            )
            return int((await cursor.fetchone())[0])

    async def queue_index_job(self, document_id: str, checksum: str, force: bool) -> tuple[str | None, str]:
        async with await self.database.connect() as conn:
            async with conn.transaction():
                cursor = await conn.execute("SELECT source_checksum,indexing_status FROM rag_documents WHERE document_id=%s FOR UPDATE", (document_id,))
                existing = await cursor.fetchone()
                if existing and existing[0] == checksum and existing[1] == "ready" and not force:
                    return None, "ready"
                cursor = await conn.execute("SELECT id FROM indexing_jobs WHERE document_id=%s AND status IN ('queued','processing') ORDER BY created_at DESC LIMIT 1", (document_id,))
                active = await cursor.fetchone()
                if active:
                    return str(active[0]), "queued"
                await conn.execute(
                    """INSERT INTO rag_documents(document_id,owner_id,source_checksum,indexing_status,index_progress,updated_at,last_error_code)
                    VALUES (%s,current_setting('documind.owner_id'),%s,'queued',0,now(),NULL)
                    ON CONFLICT(document_id) DO UPDATE SET source_checksum=EXCLUDED.source_checksum,
                    indexing_status='queued',index_progress=0,updated_at=now(),last_error_code=NULL""",
                    (document_id, checksum),
                )
                job_id = uuid.uuid4()
                kind = "reindex" if existing and existing[0] == checksum else "index"
                await conn.execute("INSERT INTO indexing_jobs(id,document_id,owner_id,job_kind,status) VALUES (%s,%s,current_setting('documind.owner_id'),%s,'queued')", (job_id, document_id, kind))
                return str(job_id), "queued"

    async def recover_and_list_queued(self, limit: int) -> list[tuple[str, str]]:
        async with await self.database.connect() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE indexing_jobs SET status='failed',error_code='interrupted_by_restart',finished_at=now(),updated_at=now() WHERE status='processing'")
                await conn.execute("UPDATE rag_documents SET indexing_status='failed',last_error_code='interrupted_by_restart',updated_at=now() WHERE indexing_status='indexing'")
                cursor = await conn.execute("SELECT id::text,document_id FROM indexing_jobs WHERE status='queued' ORDER BY created_at LIMIT %s", (limit,))
                return [(row[0], row[1].strip()) for row in await cursor.fetchall()]

    async def mark_processing(self, job_id: str) -> tuple[str, str] | None:
        async with await self.database.connect() as conn:
            async with conn.transaction():
                cursor = await conn.execute("SELECT document_id,source_checksum FROM indexing_jobs j JOIN rag_documents d USING(document_id) WHERE j.id=%s AND j.status='queued' FOR UPDATE", (job_id,))
                row = await cursor.fetchone()
                if not row:
                    return None
                await conn.execute("UPDATE indexing_jobs SET status='processing',attempt=attempt+1,started_at=now(),updated_at=now() WHERE id=%s", (job_id,))
                await conn.execute("UPDATE rag_documents SET indexing_status='indexing',index_progress=1,updated_at=now() WHERE document_id=%s", (row[0],))
                return row[0].strip(), row[1]

    async def update_progress(self, job_id: str, progress: int) -> None:
        async with await self.database.connect() as conn:
            async with conn.transaction():
                cursor = await conn.execute("SELECT document_id FROM indexing_jobs WHERE id=%s", (job_id,))
                row = await cursor.fetchone()
                if row:
                    await conn.execute("UPDATE indexing_jobs SET progress=%s,updated_at=now() WHERE id=%s", (min(99, max(0, progress)), job_id))
                    await conn.execute("UPDATE rag_documents SET index_progress=%s,updated_at=now() WHERE document_id=%s", (min(99, max(0, progress)), row[0]))

    async def cancellation_requested(self, job_id: str) -> bool:
        async with await self.database.connect() as conn:
            cursor = await conn.execute("SELECT cancel_requested FROM indexing_jobs WHERE id=%s", (job_id,))
            row = await cursor.fetchone()
            return bool(row and row[0])

    async def cancel_job(self, job_id: str) -> bool:
        async with await self.database.connect() as conn:
            async with conn.transaction():
                cursor = await conn.execute("SELECT document_id,status FROM indexing_jobs WHERE id=%s FOR UPDATE", (job_id,))
                row = await cursor.fetchone()
                if not row or row[1] not in {"queued", "processing"}:
                    return False
                await conn.execute("UPDATE indexing_jobs SET cancel_requested=true,updated_at=now() WHERE id=%s", (job_id,))
                if row[1] == "queued":
                    await conn.execute("UPDATE indexing_jobs SET status='cancelled',finished_at=now(),updated_at=now() WHERE id=%s", (job_id,))
                    await conn.execute("UPDATE rag_documents SET indexing_status='cancelled',updated_at=now() WHERE document_id=%s", (row[0],))
                return True

    async def finish(self, job_id: str, status: str, error_code: str | None = None) -> None:
        async with await self.database.connect() as conn:
            async with conn.transaction():
                cursor = await conn.execute("SELECT document_id FROM indexing_jobs WHERE id=%s", (job_id,))
                row = await cursor.fetchone()
                if not row:
                    return
                await conn.execute("UPDATE indexing_jobs SET status=%s,error_code=%s,progress=%s,updated_at=now(),finished_at=now() WHERE id=%s", (status, error_code, 100 if status == "ready" else 0, job_id))
                await conn.execute("UPDATE rag_documents SET indexing_status=%s,index_progress=%s,last_error_code=%s,updated_at=now() WHERE document_id=%s", (status, 100 if status == "ready" else 0, error_code, row[0]))

    async def replace_index(self, *, job_id: str, document_id: str, checksum: str, model_version_id: int, chunks: list[dict[str, Any]]) -> bool:
        if not chunks:
            raise RagError("document_has_no_chunks", "There are no extracted text chunks to index.", 409)
        async with await self.database.connect() as conn:
            async with conn.transaction():
                cursor = await conn.execute("SELECT cancel_requested FROM indexing_jobs WHERE id=%s AND status='processing' FOR UPDATE", (job_id,))
                job = await cursor.fetchone()
                if not job or job[0]:
                    return False
                cursor = await conn.execute("SELECT source_checksum FROM rag_documents WHERE document_id=%s FOR UPDATE", (document_id,))
                doc = await cursor.fetchone()
                if not doc or doc[0] != checksum:
                    raise RagError("source_changed_during_indexing", "The document changed while its index was being prepared. Retry indexing.", 409)
                chunk_ids: list[str] = []
                for chunk in chunks:
                    chunk_id = chunk["id"]
                    chunk_ids.append(chunk_id)
                    text = chunk["text"]
                    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    metadata = {"kind": chunk.get("kind"), "start_char": chunk.get("start_char"), "end_char": chunk.get("end_char")}
                    await conn.execute(
                        """INSERT INTO document_chunks
                        (chunk_id,document_id,owner_id,ordinal,content_hash,chunk_text,page_number,section_heading,source_label,source_metadata,embedding,embedding_model_version_id)
                        VALUES (%s,%s,current_setting('documind.owner_id'),%s,%s,%s,%s,%s,%s,%s,%s::vector(768),%s)
                        ON CONFLICT(chunk_id) DO UPDATE SET document_id=EXCLUDED.document_id,ordinal=EXCLUDED.ordinal,
                        content_hash=EXCLUDED.content_hash,chunk_text=EXCLUDED.chunk_text,page_number=EXCLUDED.page_number,
                        section_heading=EXCLUDED.section_heading,source_label=EXCLUDED.source_label,source_metadata=EXCLUDED.source_metadata,
                        embedding=EXCLUDED.embedding,embedding_model_version_id=EXCLUDED.embedding_model_version_id,indexed_at=now()""",
                        (chunk_id, document_id, chunk["ordinal"], digest, text, chunk.get("page_number"), chunk.get("heading"), chunk.get("source_label") or chunk.get("heading") or f"Section {chunk['ordinal'] + 1}", Jsonb(metadata), _vector_literal(chunk["embedding"]), model_version_id),
                    )
                await conn.execute("DELETE FROM document_chunks WHERE document_id=%s AND NOT (chunk_id = ANY(%s::char(36)[]))", (document_id, chunk_ids))
                await conn.execute("UPDATE rag_documents SET source_checksum=%s,indexing_status='ready',index_model_version_id=%s,index_progress=100,indexed_at=now(),updated_at=now(),last_error_code=NULL WHERE document_id=%s", (checksum, model_version_id, document_id))
                await conn.execute("UPDATE indexing_jobs SET status='ready',progress=100,updated_at=now(),finished_at=now() WHERE id=%s", (job_id,))
                return True

    async def state(self, document_id: str, model_version_id: int | None = None) -> dict[str, Any] | None:
        async with await self.database.connect() as conn:
            cursor = await conn.execute(
                """SELECT d.document_id,d.indexing_status,d.index_progress,d.indexed_at,d.last_error_code,
                d.source_checksum,d.index_model_version_id,
                (SELECT count(*) FROM document_chunks c WHERE c.document_id=d.document_id),
                (SELECT count(*) FROM document_chunks c WHERE c.document_id=d.document_id AND c.embedding IS NOT NULL),
                (SELECT count(*) FROM document_chunks c WHERE c.document_id=d.document_id
                    AND c.embedding IS NOT NULL AND c.embedding_model_version_id=%s),
                (SELECT id::text FROM indexing_jobs j WHERE j.document_id=d.document_id ORDER BY created_at DESC LIMIT 1)
                FROM rag_documents d WHERE d.document_id=%s""", (model_version_id, document_id),
            )
            row = await cursor.fetchone()
            if not row:
                return None
            return {"document_id": row[0].strip(), "status": row[1], "progress": row[2],
                    "indexed_at": row[3].isoformat() if row[3] else None, "error_code": row[4],
                    "source_checksum": row[5].strip(), "index_model_version_id": row[6],
                    "chunk_count": row[7], "embedding_count": row[8],
                    "current_model_embedding_count": row[9], "job_id": row[10]}

    async def states(self, document_ids: list[str], model_version_id: int | None = None) -> dict[str, dict[str, Any]]:
        """Read owner-visible vector index state for a bounded set of sources."""
        if not document_ids:
            return {}
        async with await self.database.connect() as conn:
            cursor = await conn.execute(
                """SELECT d.document_id,d.indexing_status,d.source_checksum,d.index_progress,
                d.index_model_version_id,count(c.chunk_id),count(c.embedding),
                count(c.chunk_id) FILTER (WHERE c.embedding IS NOT NULL AND c.embedding_model_version_id=%s),
                d.last_error_code
                FROM rag_documents d LEFT JOIN document_chunks c ON c.document_id=d.document_id
                WHERE d.document_id=ANY(%s::char(32)[]) GROUP BY d.document_id""",
                (model_version_id, list(set(document_ids))),
            )
            rows = await cursor.fetchall()
        return {row[0].strip(): {"status": row[1], "source_checksum": row[2].strip(),
                "progress": row[3], "index_model_version_id": row[4], "chunk_count": row[5],
                "embedding_count": row[6], "current_model_embedding_count": row[7],
                "error_code": row[8]} for row in rows}

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        async with await self.database.connect() as conn:
            cursor = await conn.execute("SELECT id::text,document_id,job_kind,status,progress,error_code,created_at,updated_at FROM indexing_jobs WHERE id=%s", (job_id,))
            row = await cursor.fetchone()
            if not row:
                return None
            return {"id": row[0], "document_id": row[1].strip(), "kind": row[2], "status": row[3], "progress": row[4], "error_code": row[5], "created_at": row[6].isoformat(), "updated_at": row[7].isoformat()}

    async def ready_documents(self, document_ids: list[str]) -> bool:
        async with await self.database.connect() as conn:
            cursor = await conn.execute("SELECT count(*) FROM rag_documents WHERE document_id=ANY(%s::char(32)[]) AND indexing_status='ready'", (document_ids,))
            return (await cursor.fetchone())[0] == len(set(document_ids))

    async def delete_document(self, document_id: str) -> None:
        async with await self.database.connect() as conn:
            await conn.execute("DELETE FROM rag_documents WHERE document_id=%s", (document_id,))
            await conn.commit()

    async def ready_model_for_documents(self, document_ids: list[str], model_version_id: int) -> bool:
        if not document_ids:
            return False
        async with await self.database.connect() as conn:
            cursor = await conn.execute(
                """SELECT count(*) FROM (
                    SELECT d.document_id
                    FROM rag_documents d JOIN document_chunks c ON c.document_id=d.document_id
                    WHERE d.document_id=ANY(%s::char(32)[])
                      AND d.indexing_status='ready'
                      AND d.index_model_version_id=%s
                    GROUP BY d.document_id
                    HAVING count(c.chunk_id)>0
                       AND count(c.embedding)=count(c.chunk_id)
                       AND count(c.chunk_id) FILTER (
                           WHERE c.embedding IS NOT NULL AND c.embedding_model_version_id=%s
                       )=count(c.chunk_id)
                ) complete""",
                (list(set(document_ids)), model_version_id, model_version_id),
            )
            row = await cursor.fetchone()
            return bool(row and row[0] == len(set(document_ids)))

    async def semantic_search(self, document_ids: list[str], model_version_id: int, vector: list[float], limit: int) -> list[dict[str, Any]]:
        async with await self.database.connect() as conn:
            cursor = await conn.execute(
                """SELECT c.chunk_id,c.document_id,c.chunk_text,c.page_number,c.section_heading,c.source_label,
                c.embedding <=> %s::vector(768) AS cosine_distance
                FROM document_chunks c JOIN rag_documents d USING(document_id)
                WHERE c.document_id=ANY(%s::char(32)[]) AND d.indexing_status='ready'
                    AND c.embedding_model_version_id=%s
                ORDER BY c.embedding <=> %s::vector(768) LIMIT %s""",
                (_vector_literal(vector), document_ids, model_version_id, _vector_literal(vector), limit),
            )
            rows = await cursor.fetchall()
            return [self._result(row, semantic_rank=index + 1, distance=float(row[6])) for index, row in enumerate(rows)]

    async def keyword_search(self, document_ids: list[str], query: str, limit: int) -> list[dict[str, Any]]:
        async with await self.database.connect() as conn:
            cursor = await conn.execute(
                """SELECT c.chunk_id,c.document_id,c.chunk_text,c.page_number,c.section_heading,c.source_label,
                ts_rank_cd(c.search_vector, websearch_to_tsquery('simple', %s)) AS keyword_score,
                strpos(lower(c.chunk_text), lower(%s)) > 0 AS exact_match
                FROM document_chunks c JOIN rag_documents d USING(document_id)
                WHERE c.document_id=ANY(%s::char(32)[]) AND d.indexing_status='ready'
                    AND (c.search_vector @@ websearch_to_tsquery('simple', %s) OR strpos(lower(c.chunk_text), lower(%s)) > 0)
                ORDER BY exact_match DESC, keyword_score DESC, c.ordinal LIMIT %s""",
                (query, query, document_ids, query, query, limit),
            )
            rows = await cursor.fetchall()
            results = []
            for index, row in enumerate(rows):
                result = self._result(row, keyword_rank=index + 1)
                result["keyword_score"] = 1.0 if row[7] else float(row[6])
                results.append(result)
            return results

    @staticmethod
    def _result(row: Any, *, semantic_rank: int | None = None, distance: float | None = None, keyword_rank: int | None = None) -> dict[str, Any]:
        return {
            "chunk_id": row[0].strip(), "document_id": row[1].strip(), "content": row[2],
            "page_number": row[3], "section_heading": row[4], "source_label": row[5],
            "semantic_rank": semantic_rank, "cosine_distance": distance,
            "semantic_similarity": 1.0 - distance if distance is not None else None,
            "keyword_rank": keyword_rank, "keyword_score": None,
        }
