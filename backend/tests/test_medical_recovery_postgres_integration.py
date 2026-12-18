"""Opt-in live PostgreSQL checks for disposable Medical recovery resources.

Set DOCUMIND_RUN_PG_INTEGRATION=1 and provide unique documind_test_661i_*
runtime/migration URLs plus a fresh temporary DATA_DIR to run these tests.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
import pytest_asyncio
from psycopg.errors import InsufficientPrivilege

from app.config import Settings
from app.documents.repository import DocumentRepository
from app.documents.storage import FileStorageService
from app.medical.deletion import MedicalDeletionService, MedicalOperationRegistry, DeletionDisposition
from app.medical.rag import MedicalDocumentAdapter, MedicalIndexingService, medical_rag_id
from app.medical.repository import MedicalRepository
from app.rag.database import RagDatabase, current_owner_id
from app.rag.errors import RagError
from app.rag.indexing import RagIndexingService
from app.rag.repository import RagRepository
from app.runtime import prepare_runtime_workspace, validate_runtime_workspace
from medical_pg_harness import (
    HarnessSafetyError,
    PgTestTarget,
    is_loopback_address,
    load_target,
    validate_database_snapshot,
    validate_directory_marker,
)


@dataclass
class PostgreSQLFixture:
    settings: Settings
    database: RagDatabase
    repository: RagRepository
    model_version_id: int
    medical_repository: MedicalRepository
    document_repository: DocumentRepository
    data_dir: Path
    target: PgTestTarget


def _new_medical_repository(fixture: PostgreSQLFixture) -> MedicalRepository:
    workspace = fixture.data_dir / f"medical-{uuid.uuid4().hex}"
    workspace.mkdir(mode=0o700)
    path = workspace / "documents.sqlite3"
    DocumentRepository(path).initialize()
    repository = MedicalRepository(path)
    repository.initialize()
    return repository


async def _verify_database_target(target: PgTestTarget, url: str, role: str) -> None:
    async with await psycopg.AsyncConnection.connect(
        url, connect_timeout=3, autocommit=True,
        options="-c default_transaction_read_only=on",
    ) as connection:
        basic = await (await connection.execute(
            """SELECT current_database(),current_schema(),current_user,r.rolsuper,r.rolbypassrls,
                inet_server_addr()::text,inet_server_port(),d.oid
            FROM pg_roles r JOIN pg_database d ON d.datname=current_database()
            WHERE r.rolname=current_user"""
        )).fetchone()
        marker = await (await connection.execute(
            """SELECT run_id,database_name,database_oid,cluster_system_identifier
            FROM documind_test_meta.run_identity"""
        )).fetchall()
        schema_migrations = await (await connection.execute(
            "SELECT to_regclass('public.schema_migrations') IS NOT NULL"
        )).fetchone()
        app_tables = await (await connection.execute(
            """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m') ORDER BY c.relname"""
        )).fetchall()
        extension = await (await connection.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"
        )).fetchone()
    if not basic or len(marker) != 1:
        raise HarnessSafetyError("database identity or unique ownership record is unavailable")
    snapshot = {
        "database": basic[0], "schema": basic[1], "role": basic[2],
        "superuser": basic[3], "bypass_rls": basic[4], "server_address": basic[5],
        "server_port": basic[6], "database_oid": str(basic[7]),
        "cluster_system_identifier": target.cluster_system_identifier,
        "ownership": {"run_id": marker[0][0], "database_name": marker[0][1],
                      "database_oid": str(marker[0][2]),
                      "cluster_system_identifier": str(marker[0][3])},
        "schema_migrations_exists": schema_migrations[0],
        "application_tables": [row[0] for row in app_tables],
    }
    validate_database_snapshot(snapshot, target, role)
    if not extension or extension[0] != "0.8.7":
        raise HarnessSafetyError("disposable database does not have the expected pgvector extension")


async def _preflight_disposable_target(target: PgTestTarget) -> dict[str, str]:
    manifest, runtime_marker = validate_directory_marker(target)
    if sorted(path.name for path in target.data_dir.iterdir()) != [".documind-runtime.json", "documents"]:
        raise HarnessSafetyError("SQLite runtime directory is not fresh")
    if sorted(path.name for path in target.storage_dir.iterdir()) != [".documind-test-storage.json"]:
        raise HarnessSafetyError("Medical file-storage directory is not fresh")
    if runtime_marker.get("test_run_id") != target.run_id or manifest.get("database_oid") != target.database_oid:
        raise HarnessSafetyError("runtime and PostgreSQL ownership identities do not match")

    pg_ctl_status = subprocess.run([str(target.pg_ctl), "-D", str(target.pgdata), "status"],
                                   capture_output=True, text=True, check=False)
    if pg_ctl_status.returncode != 0:
        raise HarnessSafetyError("the owned disposable PostgreSQL cluster is not running")
    pid_file = target.pgdata / "postmaster.pid"
    if pid_file.is_symlink() or not pid_file.is_file():
        raise HarnessSafetyError("disposable PostgreSQL postmaster identity is missing")
    pid = pid_file.read_text(encoding="utf-8").splitlines()[0]
    listener = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{target.port}", "-sTCP:LISTEN", "-t"],
        capture_output=True, text=True, check=False,
    )
    if pid not in listener.stdout.split():
        raise HarnessSafetyError("the test port listener is not the owned PostgreSQL postmaster")

    async with await psycopg.AsyncConnection.connect(
        target.admin_url, connect_timeout=3, autocommit=True,
        options="-c default_transaction_read_only=on",
    ) as connection:
        identity = await (await connection.execute(
            """SELECT current_database(),current_user,r.rolsuper,r.rolbypassrls,
                inet_server_addr()::text,inet_server_port(),
                (SELECT system_identifier::text FROM pg_control_system()),
                (SELECT oid::text FROM pg_database WHERE datname=%s)
            FROM pg_roles r WHERE r.rolname=current_user""",
            (target.database_name,),
        )).fetchone()
    checks = {
        "admin_database": bool(identity and identity[0] == "postgres"),
        "admin_role": bool(identity and identity[1] == "postgres"),
        "admin_privilege": bool(identity and identity[2] is True),
            "loopback_address": bool(identity and is_loopback_address(identity[4])),
        "port": bool(identity and identity[5] == target.port),
        "cluster_id": bool(identity and identity[6] == target.cluster_system_identifier),
        "database_oid": bool(identity and str(identity[7]) == str(target.database_oid)),
    }
    failed_checks = [name for name, passed in checks.items() if not passed]
    if failed_checks:
        raise HarnessSafetyError(
            "cluster-admin identity preflight failed checks: " + ",".join(failed_checks)
        )
    controldata = target.pg_ctl.parent / "pg_controldata"
    control = subprocess.run([str(controldata), "-D", str(target.pgdata)],
                              capture_output=True, text=True, check=False)
    actual_system_id = next((line.split(":", 1)[1].strip() for line in control.stdout.splitlines()
                             if line.startswith("Database system identifier:")), None)
    if control.returncode != 0 or actual_system_id != target.cluster_system_identifier:
        raise HarnessSafetyError("PostgreSQL data directory does not match the owned cluster marker")

    await _verify_database_target(target, target.runtime_url, "runtime")
    await _verify_database_target(target, target.migration_url, "migration")
    return runtime_marker


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def pg_env() -> PostgreSQLFixture:
    try:
        target = load_target()
    except HarnessSafetyError as error:
        pytest.fail(str(error))
    if target is None:
        pytest.skip("live PostgreSQL integration requires explicit disposable test resources")
    settings = Settings(
        _env_file=None,
        runtime_environment="testing",
        data_dir=target.data_dir,
        personal_data_dir=target.personal_data_dir,
        personal_database_name=target.personal_database_name,
        rag_enabled=True,
        database_url=target.runtime_url,
        database_migration_url=target.migration_url,
    )
    database = RagDatabase(settings)
    if await database.validate_identity() != target.database_name:
        pytest.fail("runtime identity validation returned a different database")
    runtime_marker = await _preflight_disposable_target(target)
    marker = validate_runtime_workspace(settings)
    if marker != runtime_marker:
        pytest.fail("isolated test runtime ownership marker changed after preflight")
    marker = prepare_runtime_workspace(settings, marker)
    if marker is None or not marker.get("workspace_id"):
        pytest.fail("isolated test runtime marker was not established")

    document_repository = DocumentRepository(target.data_dir / "documents.sqlite3")
    document_repository.initialize()
    medical_repository = MedicalRepository(target.data_dir / "documents.sqlite3")
    medical_repository.initialize()
    with medical_repository.connect() as connection:
        sqlite_version = connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    if sqlite_version != 9:
        pytest.fail("disposable SQLite schema did not initialize at migration 009")

    # Every cluster, database, role, ownership marker, and storage preflight has
    # completed before the first schema mutation.
    await database.migrate()
    async with await psycopg.AsyncConnection.connect(
        target.migration_url, connect_timeout=3, autocommit=True,
        options="-c default_transaction_read_only=on",
    ) as connection:
        pg_version = await (await connection.execute("SELECT MAX(version) FROM schema_migrations")).fetchone()
        extension = await (await connection.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"
        )).fetchone()
        rls = await (await connection.execute(
            """SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
            WHERE relname = ANY(%s::text[]) ORDER BY relname""",
            (["rag_documents", "indexing_jobs", "document_chunks"],),
        )).fetchall()
        if pg_version != (4,) or not extension or extension[0] != "0.8.7":
            pytest.fail("disposable PostgreSQL migrations or pgvector version verification failed")
        if rls != [("document_chunks", True, True), ("indexing_jobs", True, True),
                   ("rag_documents", True, True)]:
            pytest.fail("forced row-level security is not enabled on every scoped table")

    repository = RagRepository(database)
    model_version_id = await repository.ensure_model_version(
        "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1", 2048,
    )
    return PostgreSQLFixture(settings, database, repository, model_version_id,
                              medical_repository, document_repository, target.data_dir, target)


@contextmanager
def _as_owner(owner_id: str):
    token = current_owner_id.set(owner_id)
    try:
        yield
    finally:
        current_owner_id.reset(token)


def _synthetic_vector(ordinal: int = 0) -> list[float]:
    vector = [0.0] * 768
    vector[ordinal % len(vector)] = 1.0
    return vector


async def _store_projection(
    fixture: PostgreSQLFixture,
    owner_id: str,
    document_id: str,
    checksum: str,
    *,
    model_version_id: int | None = None,
    chunk_count: int = 1,
) -> str:
    repository = fixture.repository
    version_id = model_version_id or fixture.model_version_id
    with _as_owner(owner_id):
        job_id, status = await repository.queue_index_job(document_id, checksum, force=True)
        assert status == "queued" and job_id
        marked = await repository.mark_processing(job_id)
        assert marked == (document_id, checksum)
        chunks = [{
            "id": str(uuid.uuid4()),
            "ordinal": ordinal,
            "text": f"Synthetic evidence token {owner_id} document {document_id} chunk {ordinal}",
            "page_number": 1,
            "heading": "Synthetic report",
            "source_label": "Synthetic report",
            "embedding": _synthetic_vector(ordinal),
        } for ordinal in range(chunk_count)]
        assert await repository.replace_index(
            job_id=job_id,
            document_id=document_id,
            checksum=checksum,
            model_version_id=version_id,
            chunks=chunks,
        )
    return job_id


def _local_projection(
    owner_id: str,
    record_id: str,
    document_id: str,
    checksum: str,
    *,
    chunk_count: int = 1,
) -> dict[str, object]:
    return {
        "owner_id": owner_id,
        "record_id": record_id,
        "document_id": document_id,
        "sha256": checksum,
        "index_source_checksum": checksum,
        "index_status": "ready",
        "index_chunk_count": chunk_count,
    }


async def _indexed_medical_source(
    fixture: PostgreSQLFixture,
    *,
    fail_projection_cleanup: bool = False,
    include_projection: bool = True,
):
    owner = str(uuid.uuid4())
    repository = fixture.medical_repository
    record_id = repository.create_record(owner)["record_id"]
    document_id = uuid.uuid4().hex
    source_text = f"Synthetic laboratory evidence {document_id}."
    checksum = hashlib.sha256(source_text.encode()).hexdigest()
    storage = FileStorageService(fixture.settings, fixture.settings.max_document_size_bytes,
                                 fixture.settings.max_document_pages, namespace="medical_documents")
    storage.initialize()
    storage_key = f"{owner}/{document_id}.txt"
    source_path = storage.path_for_key(storage_key)
    source_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    source_path.write_text(source_text, encoding="utf-8")
    repository.create_upload(owner_id=owner, record_id=record_id, require_existing_record=True, document={
        "document_id": document_id, "original_filename": "synthetic-lab.txt", "file_type": "txt",
        "file_size": source_path.stat().st_size, "sha256": checksum, "storage_key": storage_key,
    })
    repository.set_document_status(owner, document_id, "ready", extracted_chars=source_path.stat().st_size)
    rag_id = medical_rag_id(owner, record_id, document_id)
    chunk_text = source_text
    repository.replace_document_chunks(owner, record_id, document_id, rag_id, checksum, [{
        "chunk_id": str(uuid.uuid4()), "ordinal": 0, "content_hash": hashlib.sha256(chunk_text.encode()).hexdigest(),
        "chunk_text": chunk_text, "source_label": "Synthetic laboratory evidence",
    }])
    repository.set_document_index(owner, record_id, document_id, rag_id, checksum, "ready", 100)
    if include_projection:
        await _store_projection(fixture, owner, rag_id, checksum)

    class Embeddings:
        async def model_identity(self):
            return "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1"

        async def close(self):
            return None

    operations = MedicalOperationRegistry(repository)
    adapter = MedicalDocumentAdapter(repository, operations)
    indexer = RagIndexingService(fixture.settings, adapter, fixture.repository, Embeddings())
    indexer.model_version_id = fixture.model_version_id
    indexer.ready = True
    indexing = MedicalIndexingService(repository, storage, indexer, max_pages=3, max_chars=10000)
    cleanup = indexing
    if fail_projection_cleanup:
        real_cleanup = indexing
        class FailOnceProjectionCleanup:
            failed = False

            async def delete_index(self, requested_owner: str, requested_record: str, requested_document: str) -> None:
                if not self.failed:
                    self.failed = True
                    raise RuntimeError("synthetic projection cleanup outage")
                await real_cleanup.delete_index(requested_owner, requested_record, requested_document)

        cleanup = FailOnceProjectionCleanup()
    deletion = MedicalDeletionService(repository, cleanup, storage, operations)
    return owner, record_id, document_id, rag_id, checksum, source_path, repository, operations, indexer, indexing, deletion


@pytest.mark.asyncio
async def test_real_migrations_roles_rls_and_pgvector_identity(pg_env: PostgreSQLFixture) -> None:
    async with await psycopg.AsyncConnection.connect(
        pg_env.settings.database_url, connect_timeout=3, autocommit=True,
        options="-c default_transaction_read_only=on",
    ) as connection:
        role = await (await connection.execute(
            "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        )).fetchone()
        can_read_migration_ledger = await (await connection.execute(
            "SELECT has_table_privilege(current_user,'schema_migrations','SELECT')"
        )).fetchone()
        assert role == (False, False)
        assert can_read_migration_ledger == (False,)


@pytest.mark.asyncio
async def test_real_projection_state_matrix_and_missing_projection_is_fail_closed(pg_env: PostgreSQLFixture) -> None:
    owner = "synthetic-matrix-owner"
    record = "synthetic-matrix-record"
    current_checksum = "a" * 64
    current_model = pg_env.model_version_id
    stale_model = await pg_env.repository.ensure_model_version(
        "nomic-embed-text:latest", "synthetic-stale-model-version", 2048,
    )
    assert stale_model != current_model

    valid_id = uuid.uuid4().hex
    stale_id = uuid.uuid4().hex
    empty_id = uuid.uuid4().hex
    mismatch_id = uuid.uuid4().hex
    checksum_id = uuid.uuid4().hex
    missing_id = uuid.uuid4().hex
    await _store_projection(pg_env, owner, medical_rag_id(owner, record, valid_id), current_checksum)
    await _store_projection(pg_env, owner, medical_rag_id(owner, record, stale_id), current_checksum,
                            model_version_id=stale_model)

    empty_rag_id = medical_rag_id(owner, record, empty_id)
    await _store_projection(pg_env, owner, empty_rag_id, current_checksum)
    with _as_owner(owner):
        async with await pg_env.database.connect() as connection:
            await connection.execute("DELETE FROM document_chunks WHERE document_id=%s", (empty_rag_id,))
    await _store_projection(pg_env, owner, medical_rag_id(owner, record, mismatch_id), current_checksum,
                            chunk_count=2)
    await _store_projection(pg_env, owner, medical_rag_id(owner, record, checksum_id), "b" * 64)

    rows = [
        _local_projection(owner, record, valid_id, current_checksum),
        _local_projection(owner, record, stale_id, current_checksum),
        _local_projection(owner, record, empty_id, current_checksum),
        _local_projection(owner, record, mismatch_id, current_checksum, chunk_count=1),
        _local_projection(owner, record, checksum_id, current_checksum),
        _local_projection(owner, record, missing_id, current_checksum),
    ]
    service = MedicalIndexingService(
        pg_env.medical_repository, None,
        type("Indexer", (), {"model_version_id": current_model, "repository": pg_env.repository})(),
        max_pages=2, max_chars=1000,
    )
    states = await service.persisted_states(owner, rows)
    actual = {row["document_id"]: states[medical_rag_id(owner, record, row["document_id"])]["status"] for row in rows}
    assert actual == {
        valid_id: "ready",
        stale_id: "stale",
        empty_id: "incomplete",
        mismatch_id: "incomplete",
        checksum_id: "stale",
        missing_id: "missing",
    }
    assert not states[medical_rag_id(owner, record, missing_id)]["ready"]


@pytest.mark.asyncio
async def test_real_owner_rls_blocks_foreign_reads_writes_and_deletes(pg_env: PostgreSQLFixture) -> None:
    owner_a, owner_b = "synthetic-rls-owner-a", "synthetic-rls-owner-b"
    document_id, checksum = uuid.uuid4().hex, "c" * 64
    job_id = await _store_projection(pg_env, owner_a, document_id, checksum)

    with _as_owner(owner_b):
        assert await pg_env.repository.states([document_id], pg_env.model_version_id) == {}
        assert await pg_env.repository.get_job(job_id) is None
        await pg_env.repository.delete_document(document_id)
        with pytest.raises(InsufficientPrivilege):
            async with await pg_env.database.connect() as connection:
                await connection.execute(
                    """INSERT INTO rag_documents
                    (document_id,owner_id,source_checksum,indexing_status)
                    VALUES (%s,%s,%s,'queued')""",
                    (uuid.uuid4().hex, owner_a, checksum),
                )
                await connection.commit()

    with _as_owner(owner_a):
        assert (await pg_env.repository.state(document_id, pg_env.model_version_id))["status"] == "ready"
        assert await pg_env.repository.ready_model_for_documents([document_id], pg_env.model_version_id)


@pytest.mark.asyncio
async def test_real_projection_is_idempotent_and_supports_shared_document_retrieval(pg_env: PostgreSQLFixture) -> None:
    owner, document_id, checksum = "synthetic-rag-owner", uuid.uuid4().hex, "d" * 64
    await _store_projection(pg_env, owner, document_id, checksum, chunk_count=2)
    with _as_owner(owner):
        state = await pg_env.repository.state(document_id, pg_env.model_version_id)
        assert state["status"] == "ready"
        assert (state["chunk_count"], state["embedding_count"], state["current_model_embedding_count"]) == (2, 2, 2)
        assert await pg_env.repository.ready_model_for_documents([document_id], pg_env.model_version_id)
        semantic = await pg_env.repository.semantic_search([document_id], pg_env.model_version_id,
                                                           _synthetic_vector(), 5)
        keyword = await pg_env.repository.keyword_search([document_id], "Synthetic evidence token", 5)
        assert len(semantic) == len(keyword) == 2
        assert {row["document_id"] for row in semantic + keyword} == {document_id}
        before = await pg_env.repository.states([document_id], pg_env.model_version_id)
        existing_job, existing_status = await pg_env.repository.queue_index_job(
            document_id, checksum, force=False,
        )
        assert existing_job is None and existing_status == "ready"
        after = await pg_env.repository.states([document_id], pg_env.model_version_id)
        assert after[document_id]["status"] == "ready"
        assert after[document_id]["chunk_count"] == before[document_id]["chunk_count"] == 2


@pytest.mark.asyncio
async def test_single_process_concurrent_retry_requests_share_one_real_pg_job(pg_env: PostgreSQLFixture) -> None:
    owner, document_id, checksum = "synthetic-concurrent-owner", uuid.uuid4().hex, "e" * 64

    class Documents:
        def get_document(self, requested_owner: str, requested_document: str):
            assert (requested_owner, requested_document) == (owner, document_id)
            return type("Document", (), {"extraction_status": "ready", "sha256": checksum})()

        def mark_preparing(self, *_args):
            return None

    class Embeddings:
        async def model_identity(self):
            return "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1"

        async def close(self):
            return None

    indexer = RagIndexingService(pg_env.settings, Documents(), pg_env.repository, Embeddings())
    indexer.model_version_id = pg_env.model_version_id
    indexer.ready = True
    results = await asyncio.gather(*[
        indexer.index_now(owner, document_id, force=True) for _ in range(8)
    ])
    assert len({result["job_id"] for result in results}) == 1
    with _as_owner(owner):
        async with await pg_env.database.connect() as connection:
            count = await (await connection.execute(
                "SELECT count(*) FROM indexing_jobs WHERE document_id=%s", (document_id,),
            )).fetchone()
            assert count == (1,)
    await indexer.stop()


@pytest.mark.asyncio
async def test_real_recovery_rebuilds_missing_sqlite_and_postgres_projection_once_without_ollama(pg_env: PostgreSQLFixture) -> None:
    owner, record_id, document_id = "synthetic-recovery-owner", "synthetic-recovery-record", uuid.uuid4().hex
    medical = _new_medical_repository(pg_env)
    source_path = medical.database_path.parent / "synthetic-source.txt"
    source_text = "Synthetic clinical document for deterministic index recovery."
    source_path.write_text(source_text, encoding="utf-8")
    checksum = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    medical.create_upload(owner_id=owner, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
        "file_size": source_path.stat().st_size, "sha256": checksum, "storage_key": "synthetic/source.txt",
    })
    medical.set_document_status(owner, document_id, "ready", extracted_chars=len(source_text))
    rag_id = medical_rag_id(owner, record_id, document_id)
    assert medical.document_index(owner, record_id, document_id) is None

    class Embeddings:
        async def model_identity(self):
            return "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1"

        async def embed_batch(self, texts: list[str], _kind: str):
            return [_synthetic_vector(index) for index, _ in enumerate(texts)]

        async def close(self):
            return None

    class Storage:
        def path_for_key(self, _key: str) -> Path:
            return source_path

    operations = MedicalOperationRegistry(medical)
    indexer = RagIndexingService(pg_env.settings, MedicalDocumentAdapter(medical, operations), pg_env.repository, Embeddings())
    indexer.model_version_id = pg_env.model_version_id
    indexer.ready = True
    service = MedicalIndexingService(medical, Storage(), indexer, max_pages=3, max_chars=10000)

    assert await service.recover_ready_documents() == 1
    queued_owner, job_id, queued_document_id = indexer.queue.get_nowait()
    assert (queued_owner, queued_document_id) == (owner, rag_id)
    token = current_owner_id.set(owner)
    try:
        await indexer._run_job(owner, job_id, rag_id)
    finally:
        current_owner_id.reset(token)
    recovered_state = medical.document_index(owner, record_id, document_id)
    assert recovered_state["status"] == "ready", (
        recovered_state["status"], recovered_state.get("last_error_code"),
    )
    assert await service.recover_ready_documents() == 0
    with _as_owner(owner):
        projection = await pg_env.repository.state(rag_id, pg_env.model_version_id)
        assert projection["status"] == "ready" and projection["chunk_count"] == 1
        jobs = await (await pg_env.database.connect()).execute(
            "SELECT count(*) FROM indexing_jobs WHERE document_id=%s", (rag_id,),
        )
        assert await jobs.fetchone() == (1,)
    await indexer.stop()


@pytest.mark.asyncio
async def test_real_medical_deletion_removes_sqlite_file_and_rls_projection(pg_env: PostgreSQLFixture) -> None:
    owner, record, document, rag_id, _checksum, path, medical, _ops, _indexer, _indexing, deletion = await _indexed_medical_source(pg_env)
    assert path.is_file() and medical.document_index(owner, record, document) is not None
    outcome = await deletion.delete_document(owner, record, document)
    assert outcome.disposition is DeletionDisposition.COMPLETED
    assert not path.exists()
    assert medical.active_document(owner, document) is None
    assert medical.document_index(owner, record, document) is None
    assert medical.medical_chunks_by_rag_id(owner, rag_id) == []
    with _as_owner(owner):
        assert await pg_env.repository.state(rag_id, pg_env.model_version_id) is None


@pytest.mark.asyncio
async def test_real_medical_projection_failure_stays_pending_until_authorized_retry(pg_env: PostgreSQLFixture) -> None:
    owner, record, document, rag_id, _checksum, path, medical, _ops, _indexer, _indexing, deletion = await _indexed_medical_source(
        pg_env, fail_projection_cleanup=True,
    )
    failed = await deletion.delete_document(owner, record, document)
    assert failed.disposition is DeletionDisposition.PENDING
    pending = medical.pending_document_deletion(owner, document)
    assert pending and pending["deletion_last_error_code"] == "projection_cleanup_pending"
    assert path.is_file() and medical.active_document(owner, document) is None
    assert medical.ready_documents_for_record(owner, record) == []
    with _as_owner(owner):
        assert await pg_env.repository.state(rag_id, pg_env.model_version_id) is not None
    foreign = await deletion.retry_pending(f"foreign-{uuid.uuid4().hex}", record, document)
    assert foreign.disposition is DeletionDisposition.UNKNOWN
    retried = await deletion.retry_pending(owner, record, document)
    assert retried.disposition is DeletionDisposition.COMPLETED
    assert not path.exists() and medical.pending_document_deletion(owner, document) is None
    with _as_owner(owner):
        assert await pg_env.repository.state(rag_id, pg_env.model_version_id) is None


@pytest.mark.asyncio
async def test_real_pending_deletion_resumes_after_service_recreation_without_reindex(pg_env: PostgreSQLFixture) -> None:
    owner, record, document, rag_id, _checksum, path, medical, _ops, _indexer, indexing, deletion = await _indexed_medical_source(pg_env)
    assert medical.accept_document_deletion(owner, record, document) is not None
    assert medical.ready_documents_for_record(owner, record) == []

    # Recreate process-local orchestration over the same fresh synthetic runtime;
    # the durable SQLite intent is the only state carried across this boundary.
    operations_after_restart = MedicalOperationRegistry(medical)
    restarted_adapter = MedicalDocumentAdapter(medical, operations_after_restart)
    class RestartEmbeddings:
        async def model_identity(self):
            return "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1"
        async def close(self):
            return None
    restarted_indexer = RagIndexingService(pg_env.settings, restarted_adapter, pg_env.repository, RestartEmbeddings())
    restarted_indexer.model_version_id = pg_env.model_version_id
    restarted_indexer.ready = True
    restarted_indexing = MedicalIndexingService(medical, indexing.storage, restarted_indexer, max_pages=3, max_chars=10000)
    restarted_deletion = MedicalDeletionService(medical, restarted_indexing, indexing.storage, operations_after_restart)
    report = await restarted_deletion.recover_pending()
    assert (report.selected, report.completed, report.pending) == (1, 1, 0)
    assert not path.exists() and medical.active_document(owner, document) is None
    assert medical.document_index(owner, record, document) is None
    with _as_owner(owner):
        assert await pg_env.repository.state(rag_id, pg_env.model_version_id) is None
    with pytest.raises(RagError, match="not found"):
        await restarted_indexing.prepare_and_enqueue(owner, record, document)


@pytest.mark.asyncio
async def test_real_deletion_cancels_active_indexing_before_projection_cleanup(pg_env: PostgreSQLFixture) -> None:
    owner, record, document, rag_id, checksum, path, medical, operations, indexer, _indexing, deletion = await _indexed_medical_source(
        pg_env, include_projection=False,
    )

    class BlockingEmbeddings:
        started = asyncio.Event()
        release = asyncio.Event()

        async def model_identity(self):
            return "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1"

        async def embed_batch(self, texts: list[str], _kind: str):
            self.started.set()
            await self.release.wait()
            return [_synthetic_vector(index) for index, _ in enumerate(texts)]

        async def close(self):
            return None

    embeddings = BlockingEmbeddings()
    indexer.embeddings = embeddings
    owner_token = current_owner_id.set(owner)
    try:
        job_id, status = await indexer.repository.queue_index_job(rag_id, checksum, force=True)
    finally:
        current_owner_id.reset(owner_token)
    assert status == "queued" and job_id
    indexer.queue.put_nowait((owner, job_id, rag_id))
    indexer.scheduled_jobs.add(job_id)
    indexer.worker = asyncio.create_task(indexer._work())
    await asyncio.wait_for(embeddings.started.wait(), timeout=5)

    delete_task = asyncio.create_task(deletion.delete_document(owner, record, document))
    for _ in range(100):
        if medical.pending_document_deletion(owner, document) is not None:
            break
        await asyncio.sleep(0.01)
    assert medical.pending_document_deletion(owner, document) is not None
    assert not delete_task.done()
    # Model work completes after the durable delete intent; the worker sees its
    # cancellation flag before writing/replacing the PostgreSQL projection.
    embeddings.release.set()
    outcome = await asyncio.wait_for(delete_task, timeout=10)
    assert outcome.disposition is DeletionDisposition.COMPLETED
    assert not path.exists() and medical.active_document(owner, document) is None
    assert medical.document_index(owner, record, document) is None
    with _as_owner(owner):
        assert await pg_env.repository.state(rag_id, pg_env.model_version_id) is None
        # Final deletion removes the indexing job with the projection; the
        # durable source and projection must both be absent after cancellation.
        assert await pg_env.repository.get_job(job_id) is None
    assert operations._active == {}
    await indexer.stop()


@pytest.mark.asyncio
async def test_durable_sqlite_recovery_pages_over_100_documents_with_real_pg_batches(pg_env: PostgreSQLFixture) -> None:
    owner, record_id = "synthetic-many-documents-owner", "synthetic-many-documents-record"
    medical = _new_medical_repository(pg_env)
    for index in range(205):
        document_id = f"{index:032x}"
        medical.create_upload(owner_id=owner, record_id=record_id, document={
            "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
            "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/{index}.txt",
        })
        medical.set_document_status(owner, document_id, "ready")

    first = medical.recovery_candidates(1000)
    restarted = MedicalRepository(medical.database_path)
    second = restarted.recovery_candidates(1000)
    third = MedicalRepository(medical.database_path).recovery_candidates(1000)
    assert [len(first), len(second), len(third)] == [100, 100, 100]
    # The SQL calls are real and each run's selected documents are read as bounded
    # owner-scoped batches, not one PostgreSQL query per document.
    calls: list[int] = []
    for batch in (first, second, third):
        grouped: dict[str, list[str]] = {}
        for row in batch:
            grouped.setdefault(row["owner_id"], []).append(
                medical_rag_id(row["owner_id"], row["record_id"], row["document_id"])
            )
        for requested_owner, ids in grouped.items():
            with _as_owner(requested_owner):
                states = await pg_env.repository.states(ids, pg_env.model_version_id)
            calls.append(len(ids))
            assert states == {}
    assert calls == [100, 100, 100]
    assert len({row["document_id"] for row in first + second}) == 200
    assert len({row["document_id"] for row in third}) == 100


@pytest.mark.asyncio
async def test_durable_sqlite_recovery_rotates_beyond_100_owners_with_real_pg_queries(pg_env: PostgreSQLFixture) -> None:
    medical = _new_medical_repository(pg_env)
    owners = [f"synthetic-many-owner-{index:03d}" for index in range(105)]
    for index, owner in enumerate(owners):
        document_id = f"{index:032x}"
        medical.create_upload(owner_id=owner, record_id=f"synthetic-record-{index:03d}", document={
            "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
            "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/owner-{index}.txt",
        })
        medical.set_document_status(owner, document_id, "ready")

    batches = [medical.recovery_candidates(1000) for _ in range(1)]
    batches.append(MedicalRepository(medical.database_path).recovery_candidates(1000))
    batches.append(MedicalRepository(medical.database_path).recovery_candidates(1000))
    assert [len(batch) for batch in batches] == [100, 100, 100]
    queried: set[str] = set()
    for batch in batches:
        for row in batch:
            owner = row["owner_id"]
            if owner in queried:
                continue
            rag_id = medical_rag_id(owner, row["record_id"], row["document_id"])
            with _as_owner(owner):
                assert await pg_env.repository.states([rag_id], pg_env.model_version_id) == {}
            queried.add(owner)
    assert queried == set(owners)


@pytest.mark.asyncio
async def test_projection_failure_is_simulated_and_does_not_mutate_sqlite_or_starve_next_owner(pg_env: PostgreSQLFixture) -> None:
    owner_a, owner_b = "synthetic-failing-owner-a", "synthetic-healthy-owner-b"
    medical = _new_medical_repository(pg_env)
    for index in range(100):
        document_id = f"a{index:031x}"
        medical.create_upload(owner_id=owner_a, record_id="synthetic-record-a", document={
            "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
            "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/a-{index}.txt",
        })
        medical.set_document_status(owner_a, document_id, "ready")
        if index == 0:
            medical.set_document_index(owner_a, "synthetic-record-a", document_id,
                medical_rag_id(owner_a, "synthetic-record-a", document_id), f"{index:064x}", "ready", 100)
    owner_b_doc = uuid.uuid4().hex
    owner_b_checksum = "9" * 64
    medical.create_upload(owner_id=owner_b, record_id="synthetic-record-b", document={
        "document_id": owner_b_doc, "original_filename": "synthetic.txt", "file_type": "txt",
        "file_size": 1, "sha256": owner_b_checksum, "storage_key": "synthetic/b.txt",
    })
    medical.set_document_status(owner_b, owner_b_doc, "ready")
    owner_b_rag_id = medical_rag_id(owner_b, "synthetic-record-b", owner_b_doc)
    medical.replace_document_chunks(owner_b, "synthetic-record-b", owner_b_doc, owner_b_rag_id,
        owner_b_checksum, [{"chunk_id": str(uuid.uuid4()), "ordinal": 0,
        "content_hash": "8" * 64, "chunk_text": "Synthetic owner B evidence",
        "page_number": 1, "section_heading": "Report", "source_label": "Report"}])
    await _store_projection(pg_env, owner_b, owner_b_rag_id, owner_b_checksum)
    medical.set_document_index(owner_b, "synthetic-record-b", owner_b_doc, owner_b_rag_id,
                               owner_b_checksum, "ready", 100)

    calls: list[tuple[str, int]] = []

    class InjectedOwnerFailure:
        async def states(self, ids: list[str], version_id: int):
            owner = current_owner_id.get()
            calls.append((str(owner), len(ids)))
            if owner == owner_a:
                # Controlled application-layer failure injection, not a database
                # outage: owner A fails before its PostgreSQL query is issued.
                raise ConnectionError("synthetic owner-specific outage")
            assert owner == owner_b
            return await pg_env.repository.states(ids, version_id)

    class Indexer:
        ready = True
        model_version_id = pg_env.model_version_id
        repository = InjectedOwnerFailure()

        async def index_now(self, *_args, **_kwargs):
            pytest.fail("valid owner B projection must not be rebuilt")

    service = MedicalIndexingService(medical, None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    assert await service.recover_ready_documents() == 0
    first_run_calls = calls.copy()
    second_service = MedicalIndexingService(medical, None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    assert await second_service.recover_ready_documents() == 0
    assert first_run_calls == [(owner_a, 99), (owner_b, 1)]
    assert calls == [(owner_a, 99), (owner_b, 1), (owner_b, 1), (owner_a, 99)]
    assert medical.document_index(owner_a, "synthetic-record-a", "a" + "0" * 31)["status"] == "ready"
    assert medical.document_index(owner_b, "synthetic-record-b", owner_b_doc)["status"] == "ready"


@pytest.mark.asyncio
async def test_actual_disposable_postgres_outage_does_not_mutate_sqlite_recovery_state(pg_env: PostgreSQLFixture) -> None:
    pgdata_value = os.environ.get("DOCUMIND_TEST_PGDATA")
    socket_value = os.environ.get("DOCUMIND_TEST_PGSOCKET")
    marker_value = os.environ.get("DOCUMIND_TEST_CLUSTER_MARKER")
    run_id = os.environ.get("DOCUMIND_TEST_RUN_ID")
    pg_ctl_value = os.environ.get("DOCUMIND_TEST_PG_CTL")
    port_value = os.environ.get("DOCUMIND_TEST_PGPORT")
    if not all((pgdata_value, socket_value, marker_value, run_id, pg_ctl_value, port_value)):
        pytest.fail("owned disposable PostgreSQL outage-test identity is incomplete")
    pgdata, socket_dir, marker_path = Path(pgdata_value), Path(socket_value), Path(marker_value)
    pg_ctl, port = Path(pg_ctl_value), int(port_value)
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker.get("run_id") == run_id and marker.get("pgdata") == str(pgdata)
    assert marker.get("port") == port and port not in {5432, 55450}
    assert pgdata.is_dir() and not pgdata.is_symlink() and not marker_path.is_symlink()

    medical = _new_medical_repository(pg_env)
    owner, record_id, document_id = "synthetic-outage-owner", "synthetic-outage-record", uuid.uuid4().hex
    checksum = "7" * 64
    medical.create_upload(owner_id=owner, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
        "file_size": 1, "sha256": checksum, "storage_key": "synthetic/outage.txt",
    })
    medical.set_document_status(owner, document_id, "ready")
    rag_id = medical_rag_id(owner, record_id, document_id)
    medical.set_document_index(owner, record_id, document_id, rag_id, checksum, "ready", 100)

    status = subprocess.run([str(pg_ctl), "-D", str(pgdata), "status"], capture_output=True, text=True)
    assert status.returncode == 0 and str(pgdata) in status.stdout + status.stderr
    pid_file = pgdata / "postmaster.pid"
    original_pid = pid_file.read_text(encoding="utf-8").splitlines()[0]
    listener_before = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True,
    )
    assert original_pid in listener_before.stdout.split()
    stopped = subprocess.run([str(pg_ctl), "-D", str(pgdata), "-m", "smart", "-w", "stop"],
                             capture_output=True, text=True)
    assert stopped.returncode == 0
    try:
        listener_stopped = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True,
        )
        assert not listener_stopped.stdout.strip()
        indexer = type("Indexer", (), {
            "ready": True,
            "model_version_id": pg_env.model_version_id,
            "repository": pg_env.repository,
        })()
        service = MedicalIndexingService(medical, None, indexer, max_pages=2, max_chars=1000)
        # This is an actual connection refusal from the owned disposable cluster,
        # distinct from the app-layer injected failure test above.
        assert await service.recover_ready_documents() == 0
        assert medical.document_index(owner, record_id, document_id)["status"] == "ready"
        assert medical.document_index(owner, record_id, document_id)["source_checksum"] == checksum
    finally:
        restarted = subprocess.run([
            str(pg_ctl), "-D", str(pgdata), "-o",
            f"-h 127.0.0.1 -k {socket_dir} -p {port}",
            "-l", str(pgdata.parent / "postgres.log"), "-w", "start",
        ], capture_output=True, text=True)
        assert restarted.returncode == 0
    new_pid = (pgdata / "postmaster.pid").read_text(encoding="utf-8").splitlines()[0]
    assert new_pid.isdigit()
    listener_after = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True,
    )
    assert new_pid in listener_after.stdout.split()
    await pg_env.repository.ensure_model_version(
        "nomic-embed-text:latest", "synthetic-deterministic-embedding-v1", 2048,
    )
