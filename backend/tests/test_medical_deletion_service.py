from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.documents.repository import DocumentRepository
from app.documents.storage import FileStorageService
from app.medical.repository import MedicalRepository
from app.medical.deletion import (
    CoordinationState,
    DeletionDisposition,
    MedicalDeletionService,
    MedicalOperationRegistry,
)
from app.medical.rag import MedicalIndexingService
from app.rag.database import current_owner_id
from runtime_test_helpers import make_test_settings


class FakeProjectionCleanup:
    def __init__(self, events: list[str] | None = None) -> None:
        self.events = events if events is not None else []
        self.failure: BaseException | None = None
        self.fail_documents: set[str] = set()
        self.calls: list[tuple[str, str, str]] = []

    async def delete_index(self, owner_id: str, record_id: str, document_id: str) -> None:
        self.events.append("projection")
        self.calls.append((owner_id, record_id, document_id))
        if self.failure is not None or document_id in self.fail_documents:
            raise self.failure or RuntimeError("synthetic projection failure")


class FakeCoordinator:
    def __init__(self, events: list[str] | None = None, *states: CoordinationState) -> None:
        self.events = events if events is not None else []
        self.states = list(states) or [CoordinationState.READY]
        self.calls: list[tuple[str, str, str]] = []

    async def wait_until_idle(self, owner_id: str, record_id: str, document_id: str,
                              timeout_seconds: float) -> CoordinationState:
        self.events.append("coordination")
        self.calls.append((owner_id, record_id, document_id))
        if len(self.states) > 1:
            return self.states.pop(0)
        return self.states[0]


def _setup(tmp_path: Path, *, states: tuple[CoordinationState, ...] = ()):
    database = tmp_path / "synthetic.sqlite3"
    DocumentRepository(database).initialize()
    repository = MedicalRepository(database)
    repository.initialize()
    owner_id, record_id, document_id = str(uuid.uuid4()), "synthetic-record", "synthetic-document"
    storage = FileStorageService(make_test_settings(data_dir=tmp_path), 1024 * 1024, 10,
                                 namespace="medical_documents")
    storage.initialize()
    storage_root = storage.root
    owner_dir = storage_root / owner_id
    owner_dir.mkdir()
    storage_key = f"{owner_id}/{uuid.uuid4().hex}.txt"
    (storage_root / storage_key).write_text("synthetic medical text", encoding="utf-8")
    repository.create_upload(owner_id=owner_id, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
        "file_size": 22, "sha256": "a" * 64, "storage_key": storage_key,
    })
    repository.set_document_status(owner_id, document_id, "ready")
    events: list[str] = []
    projection = FakeProjectionCleanup(events)
    coordinator = FakeCoordinator(events, *states)
    service = MedicalDeletionService(repository, projection, storage, coordinator,
                                     coordination_timeout_seconds=0.1)
    return repository, owner_id, record_id, document_id, storage_root, storage_key, projection, coordinator, service, events


@pytest.mark.asyncio
async def test_operation_registry_cancels_and_waits_for_document_scoped_work(tmp_path: Path) -> None:
    repo, owner, record, doc, *_ = _setup(tmp_path)
    registry = MedicalOperationRegistry(repo)
    cancelled = False
    token = None

    async def cancel() -> None:
        nonlocal cancelled
        cancelled = True
        await registry.finish(owner, record, doc, token)

    token = await registry.begin(owner, record, doc, cancel)
    assert token is not None
    assert await registry.wait_until_idle(owner, record, doc, 0.1) is CoordinationState.READY
    assert cancelled


@pytest.mark.asyncio
async def test_operation_registry_refuses_pending_source(tmp_path: Path) -> None:
    repo, owner, record, doc, *_ = _setup(tmp_path)
    assert repo.accept_document_deletion(owner, record, doc) is not None
    registry = MedicalOperationRegistry(repo)
    assert await registry.begin(owner, record, doc, lambda: None) is None


def test_service_rejects_general_document_storage_namespace(tmp_path: Path) -> None:
    repo, _owner, _record, _doc, _root, _key, projection, coordinator, _service, _events = _setup(tmp_path)
    general_storage = FileStorageService(make_test_settings(data_dir=tmp_path), 1024, 10)
    with pytest.raises(ValueError, match="dedicated Medical"):
        MedicalDeletionService(repo, projection, general_storage, coordinator)


@pytest.mark.asyncio
async def test_unknown_foreign_owner_and_wrong_record_have_no_side_effects(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, coordinator, service, _ = _setup(tmp_path)
    for identity in ((owner, "wrong-record", doc), (str(uuid.uuid4()), record, doc),
                     (owner, record, "missing-document")):
        result = await service.delete_document(*identity)
        assert result.disposition is DeletionDisposition.UNKNOWN
    assert projection.calls == [] and coordinator.calls == []
    assert (root / key).exists()
    assert repo.pending_document_deletion(owner, doc) is None


@pytest.mark.asyncio
async def test_intent_failure_precedes_all_external_side_effects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, owner, record, doc, root, key, projection, coordinator, service, _ = _setup(tmp_path)

    def fail_accept(*args, **kwargs):
        raise OSError("synthetic SQLite failure")

    monkeypatch.setattr(repo, "accept_document_deletion", fail_accept)
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.ACCEPTANCE_FAILED
    assert projection.calls == [] and coordinator.calls == []
    assert (root / key).exists()


@pytest.mark.asyncio
async def test_success_orders_coordination_projection_file_then_finalization(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, coordinator, service, events = _setup(tmp_path)
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.COMPLETED
    assert events == ["coordination", "projection"]
    assert not (root / key).exists()
    assert repo.pending_document_deletion(owner, doc) is None
    assert repo.active_document(owner, doc) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [CoordinationState.ACTIVE, CoordinationState.FAILED])
async def test_incomplete_coordination_retains_intent_and_skips_external_cleanup(tmp_path: Path,
                                                                               state: CoordinationState) -> None:
    repo, owner, record, doc, root, key, projection, coordinator, service, events = _setup(
        tmp_path, states=(state,))
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.PENDING
    assert result.error_code == "active_execution_pending"
    assert events == ["coordination"] and projection.calls == []
    assert (root / key).exists()
    assert repo.pending_document_deletion(owner, doc)["deletion_attempt_count"] == 1


@pytest.mark.asyncio
async def test_caller_cancellation_after_acceptance_retains_intent(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, coordinator, service, events = _setup(tmp_path)

    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    coordinator.wait_until_idle = cancel  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await service.delete_document(owner, record, doc)
    assert projection.calls == [] and (root / key).exists()
    pending = repo.pending_document_deletion(owner, doc)
    assert pending is not None and pending["deletion_last_error_code"] == "active_execution_pending"


@pytest.mark.asyncio
async def test_coordination_exception_and_timeout_keep_cleanup_blocked(tmp_path: Path) -> None:
    for timeout in (False, True):
        case = tmp_path / ("timeout" if timeout else "error")
        case.mkdir()
        repo, owner, record, doc, root, key, projection, coordinator, service, _ = _setup(case)

        async def fail(*args, **kwargs):
            if timeout:
                await asyncio.Event().wait()
            raise RuntimeError("synthetic coordinator failure")

        coordinator.wait_until_idle = fail  # type: ignore[method-assign]
        service.coordination_timeout_seconds = 0.01
        result = await service.delete_document(owner, record, doc)
        assert result.disposition is DeletionDisposition.PENDING
        assert result.error_code == "active_execution_pending"
        assert projection.calls == [] and (root / key).exists()
        assert repo.pending_document_deletion(owner, doc) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionError("unavailable"), RuntimeError("uncertain result")])
async def test_projection_failure_never_unlinks_original(tmp_path: Path, failure: BaseException) -> None:
    repo, owner, record, doc, root, key, projection, _, service, events = _setup(tmp_path)
    projection.failure = failure
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.PENDING
    assert result.error_code == "projection_cleanup_pending"
    assert events == ["coordination", "projection"]
    assert (root / key).exists()
    pending = repo.pending_document_deletion(owner, doc)
    assert pending["deletion_state"] == "pending"
    assert pending["deletion_last_error_code"] == "projection_cleanup_pending"


@pytest.mark.asyncio
async def test_missing_projection_is_idempotent_success_through_cleanup_contract(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    # The existing owner-scoped MedicalIndexingService delete path treats an absent row as DELETE 0.
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.COMPLETED
    assert projection.calls == [(owner, record, doc)]
    assert not (root / key).exists()


@pytest.mark.asyncio
async def test_existing_medical_index_deletion_is_owner_scoped_and_missing_projection_tolerant() -> None:
    observed: list[tuple[str | None, str]] = []

    class IndexRepository:
        async def state(self, rag_id: str):
            observed.append((current_owner_id.get(), f"state:{rag_id}"))
            return None

        async def delete_document(self, rag_id: str):
            observed.append((current_owner_id.get(), f"delete:{rag_id}"))

    service = object.__new__(MedicalIndexingService)
    service.indexer = SimpleNamespace(repository=IndexRepository())
    service.repository = object()
    await MedicalIndexingService.delete_index(service, "synthetic-owner", "synthetic-record", "synthetic-doc")
    assert len(observed) == 2
    assert all(owner == "synthetic-owner" for owner, _ in observed)
    assert observed[0][1].startswith("state:") and observed[1][1].startswith("delete:")
    assert current_owner_id.get() is None


@pytest.mark.asyncio
async def test_shared_reference_blocks_unlink_and_finalization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, owner, record, doc, root, key, projection, _, service, events = _setup(tmp_path)
    monkeypatch.setattr(repo, "has_other_storage_references", lambda *args: True)
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.BLOCKED
    assert result.error_code == "shared_storage_reference"
    assert events == ["coordination", "projection"]
    assert (root / key).exists()
    assert repo.pending_document_deletion(owner, doc) is not None


@pytest.mark.asyncio
async def test_finalization_failure_is_pending_and_replay_tolerates_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    real_finalize = repo.finalize_document_deletion
    calls = 0

    def fail_once(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("synthetic finalization failure")
        return real_finalize(*args)

    monkeypatch.setattr(repo, "finalize_document_deletion", fail_once)
    first = await service.delete_document(owner, record, doc)
    assert first.disposition is DeletionDisposition.PENDING
    assert first.error_code == "finalization_pending"
    assert not (root / key).exists() and repo.pending_document_deletion(owner, doc) is not None
    accepted = repo.pending_document_deletion(owner, doc)
    epoch = repo.current_medical_chat_context_epoch(owner, record)
    second = await service.retry_pending(owner, record, doc)
    assert second.disposition is DeletionDisposition.COMPLETED
    assert repo.pending_document_deletion(owner, doc) is None
    assert repo.current_medical_chat_context_epoch(owner, record) == epoch
    assert accepted["deletion_requested_at"] is not None
    assert len(projection.calls) == 2


@pytest.mark.asyncio
async def test_restart_after_projection_and_file_cleanup_replays_finalization(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    real_finalize = repo.finalize_document_deletion
    monkeypatch.setattr(repo, "finalize_document_deletion",
                        lambda *_args: (_ for _ in ()).throw(OSError("synthetic failure")))
    first = await service.delete_document(owner, record, doc)
    assert first.disposition is DeletionDisposition.PENDING
    assert not (root / key).exists()
    monkeypatch.setattr(repo, "finalize_document_deletion", real_finalize)
    recreated_repo = MedicalRepository(repo.database_path)
    recreated_repo.initialize()
    retry_time = datetime(2099, 1, 1, tzinfo=UTC)
    recreated_service = MedicalDeletionService(recreated_repo, projection, service.storage, FakeCoordinator(),
                                               coordination_timeout_seconds=0.1,
                                               clock=lambda: retry_time)
    result = await recreated_service.recover_pending(now=retry_time.isoformat())
    assert result.selected == 1 and result.completed == 1
    assert recreated_repo.pending_document_deletion(owner, doc) is None


@pytest.mark.asyncio
async def test_restart_replays_intent_and_projection_cleanup_failure(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    import app.medical.deletion as deletion_module

    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    fixed = datetime(2031, 1, 1, tzinfo=UTC)
    service.clock = lambda: fixed
    repo.accept_document_deletion(owner, record, doc)
    real_unlink = deletion_module.unlink_medical_file_safely
    monkeypatch.setattr(deletion_module, "unlink_medical_file_safely",
                        lambda *_args: (_ for _ in ()).throw(deletion_module.SafeMedicalFileCleanupError(
                            "file_cleanup_pending")))
    first = await service.recover_pending(now=fixed.isoformat())
    assert first.selected == 1 and first.pending == 1
    assert projection.calls == [(owner, record, doc)]
    monkeypatch.setattr(deletion_module, "unlink_medical_file_safely", real_unlink)
    recreated_repo = MedicalRepository(repo.database_path)
    recreated_repo.initialize()
    retry_time = fixed + timedelta(seconds=10)
    recreated_service = MedicalDeletionService(recreated_repo, projection, service.storage, FakeCoordinator(),
                                               coordination_timeout_seconds=0.1,
                                               clock=lambda: retry_time)
    replay = await recreated_service.recover_pending(now=retry_time.isoformat())
    assert replay.selected == 1 and replay.completed == 1
    assert len(projection.calls) == 2
    assert not (root / key).exists()


@pytest.mark.asyncio
async def test_recovery_is_bounded_and_continues_after_one_failure(tmp_path: Path) -> None:
    repo, owner, record, _doc, root, _key, projection, _, service, _ = _setup(tmp_path)
    for index in range(104):
        document_id = f"synthetic-{index:03d}"
        storage_key = f"{owner}/{uuid.uuid4().hex}.txt"
        (root / storage_key).write_text("synthetic", encoding="utf-8")
        owner_record = f"record-{owner}"
        repo.create_upload(owner_id=owner, record_id=owner_record, document={
            "document_id": document_id, "original_filename": f"{index}.txt", "file_type": "txt",
            "file_size": 9, "sha256": f"{index:064x}"[-64:], "storage_key": storage_key,
        })
        repo.set_document_status(owner, document_id, "ready")
        repo.accept_document_deletion(owner, owner_record, document_id)
    projection.fail_documents.add("synthetic-000")
    first = await service.recover_pending(limit=100)
    assert first.selected == 100 and first.completed == 99 and first.pending == 1
    second = await service.recover_pending(limit=100)
    assert second.selected == 4 and second.completed == 4
    assert len(projection.calls) == 104
    assert repo.pending_document_deletion(owner, "synthetic-000") is not None


@pytest.mark.asyncio
async def test_explicit_retry_bypasses_durable_retry_delay(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    projection.failure = RuntimeError("temporary")
    first = await service.delete_document(owner, record, doc)
    assert first.disposition is DeletionDisposition.PENDING
    projection.failure = None
    recovered = await service.recover_pending(now="2000-01-01T00:00:00+00:00")
    assert recovered.selected == 0
    result = await service.retry_pending(owner, record, doc)
    assert result.disposition is DeletionDisposition.COMPLETED


@pytest.mark.asyncio
async def test_backoff_is_deterministic_and_metadata_failure_keeps_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    fixed = datetime(2030, 1, 1, tzinfo=UTC)
    service.clock = lambda: fixed
    projection.failure = RuntimeError("temporary")
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.PENDING and result.retry_metadata_saved
    pending = repo.pending_document_deletion(owner, doc)
    assert pending["deletion_attempt_count"] == 1
    assert pending["deletion_next_attempt_at"] == "2030-01-01T00:00:05+00:00"
    accepted_at = pending["deletion_requested_at"]
    epoch = repo.current_medical_chat_context_epoch(owner, record)
    monkeypatch.setattr(repo, "record_deletion_attempt", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError()))
    service.clock = lambda: fixed.replace(second=1)
    again = await service.retry_pending(owner, record, doc)
    assert again.disposition is DeletionDisposition.PENDING and again.retry_metadata_saved is False
    still_pending = repo.pending_document_deletion(owner, doc)
    assert still_pending["deletion_state"] == "pending"
    assert still_pending["deletion_requested_at"] == accepted_at
    assert repo.current_medical_chat_context_epoch(owner, record) == epoch
    assert (root / key).exists()


@pytest.mark.asyncio
async def test_projection_cancellation_keeps_accepted_intent(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)

    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    projection.delete_index = cancel  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await service.delete_document(owner, record, doc)
    assert repo.pending_document_deletion(owner, doc)["deletion_last_error_code"] == "projection_cleanup_pending"
    assert (root / key).exists()


@pytest.mark.asyncio
async def test_duplicate_calls_serialize_cleanup_and_reuse_pending_intent(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, projection, coordinator, service, events = _setup(tmp_path)
    first_entered, continue_first = asyncio.Event(), asyncio.Event()
    coordination_calls = 0

    async def coordinate(*args, **kwargs):
        nonlocal coordination_calls
        coordination_calls += 1
        coordinator.calls.append((args[0], args[1], args[2]))
        if coordination_calls == 1:
            first_entered.set()
            await continue_first.wait()
            return CoordinationState.ACTIVE
        return CoordinationState.READY

    coordinator.wait_until_idle = coordinate  # type: ignore[method-assign]
    original_lock = service._document_lock
    second_waiting = asyncio.Event()
    lock_calls = 0

    @asynccontextmanager
    async def observe_waiter(*args, **kwargs):
        nonlocal lock_calls
        lock_calls += 1
        if lock_calls == 2:
            second_waiting.set()
        async with original_lock(*args, **kwargs):
            yield

    service._document_lock = observe_waiter  # type: ignore[method-assign]
    first = asyncio.create_task(service.delete_document(owner, record, doc))
    await first_entered.wait()
    second = asyncio.create_task(service.delete_document(owner, record, doc))
    await second_waiting.wait()
    continue_first.set()
    results = await asyncio.gather(first, second)
    assert [result.disposition for result in results] == [
        DeletionDisposition.PENDING, DeletionDisposition.COMPLETED,
    ]
    assert projection.calls == [(owner, record, doc)]
    assert len(coordinator.calls) == 2
    assert repo.pending_document_deletion(owner, doc) is None
    assert service._locks == {}


@pytest.mark.asyncio
async def test_storage_unlink_rejects_symlink_and_directory_targets(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, _, _, service, _ = _setup(tmp_path)
    target = root / key
    content = target.read_text()
    target.unlink()
    actual = root / owner / f"{uuid.uuid4().hex}.txt"
    actual.write_text(content)
    target.symlink_to(actual)
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.BLOCKED
    assert result.error_code == "unsafe_storage_path"
    assert target.is_symlink() and actual.exists()
    assert repo.pending_document_deletion(owner, doc) is not None


@pytest.mark.asyncio
async def test_storage_unlink_rejects_out_of_root_symlink_and_directory(tmp_path: Path) -> None:
    for directory_target in (False, True):
        case = tmp_path / ("directory" if directory_target else "outside")
        case.mkdir()
        repo, owner, record, doc, root, key, _, _, service, _ = _setup(case)
        target = root / key
        target.unlink()
        if directory_target:
            target.mkdir()
        else:
            outside = case / "outside.txt"
            outside.write_text("keep", encoding="utf-8")
            target.symlink_to(outside)
        result = await service.delete_document(owner, record, doc)
        assert result.disposition is DeletionDisposition.BLOCKED
        assert result.error_code == "unsafe_storage_path"
        assert target.exists() and repo.pending_document_deletion(owner, doc) is not None


@pytest.mark.asyncio
async def test_missing_original_is_idempotent_and_unlink_error_is_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.medical.deletion as deletion_module

    repo, owner, record, doc, root, key, projection, _, service, _ = _setup(tmp_path)
    (root / key).unlink()
    missing = await service.delete_document(owner, record, doc)
    assert missing.disposition is DeletionDisposition.COMPLETED

    repo, owner, record, doc, root, key, _, _, service, _ = _setup(tmp_path / "second")
    unrelated = root / owner / "keep.txt"
    unrelated.write_text("preserve", encoding="utf-8")
    monkeypatch.setattr(deletion_module, "unlink_medical_file_safely",
                        lambda *_args: (_ for _ in ()).throw(deletion_module.SafeMedicalFileCleanupError(
                            "file_cleanup_pending")))
    failed = await service.delete_document(owner, record, doc)
    assert failed.disposition is DeletionDisposition.PENDING
    assert failed.error_code == "file_cleanup_pending"
    assert (root / key).exists() and unrelated.read_text() == "preserve"


@pytest.mark.asyncio
async def test_recovery_rotates_across_owners_when_candidates_exceed_batch(tmp_path: Path) -> None:
    repo, owner_a, record, doc, root, _key, projection, _, service, _ = _setup(tmp_path)
    owners = [owner_a, str(uuid.uuid4()), str(uuid.uuid4())]
    for index in range(9):
        owner = owners[index % len(owners)]
        document_id = f"fair-{index:03d}"
        storage_key = f"{owner}/{uuid.uuid4().hex}.txt"
        (root / owner).mkdir(exist_ok=True)
        (root / storage_key).write_text("synthetic", encoding="utf-8")
        owner_record = f"record-{owner}"
        repo.create_upload(owner_id=owner, record_id=owner_record, document={
            "document_id": document_id, "original_filename": f"{index}.txt", "file_type": "txt",
            "file_size": 9, "sha256": f"{index:064x}", "storage_key": storage_key,
        })
        repo.set_document_status(owner, document_id, "ready")
        repo.accept_document_deletion(owner, owner_record, document_id)
    report = await service.recover_pending(limit=5)
    assert report.selected == 5
    selected_owners = {call[0] for call in projection.calls}
    assert len(selected_owners) == 3
    assert report.completed == 5


@pytest.mark.asyncio
async def test_invalid_storage_key_blocks_without_touching_unrelated_files(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    repo, owner, record, doc, root, key, _, _, service, _ = _setup(tmp_path)
    unrelated = root / owner / "unrelated.txt"
    unrelated.write_text("keep", encoding="utf-8")
    repo.deletion_target = lambda *_args: {"owner_id": owner, "record_id": record,
        "document_id": doc, "storage_key": "../outside.txt", "deletion_attempt_count": 0,
        "deletion_next_attempt_at": None}  # type: ignore[method-assign]
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.BLOCKED
    assert result.error_code == "unsafe_storage_path"
    assert unrelated.read_text() == "keep" and (root / key).exists()


@pytest.mark.asyncio
async def test_historical_conversation_survives_document_deletion(tmp_path: Path) -> None:
    repo, owner, record, doc, root, key, _, _, service, _ = _setup(tmp_path)
    repo.append_chat_turn(owner, record, "synthetic-conversation", "question", "answer", [])
    result = await service.delete_document(owner, record, doc)
    assert result.disposition is DeletionDisposition.COMPLETED
    assert repo.chat_history(owner, record, "synthetic-conversation")[0]["content"] == "question"
