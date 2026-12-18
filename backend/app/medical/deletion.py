"""Owner-scoped orchestration for retryable Medical document deletion.

The service is registered only in the isolated Medical runtime. It coordinates
in-process work and relies on durable repository state as the cross-operation gate.
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import AsyncIterator, Callable, Protocol

from ..documents.storage import FileStorageService, STORAGE_KEY
from .repository import MedicalRepository, _validated_timestamp

DELETION_BACKOFF_SECONDS = (5, 15, 30, 60, 120, 300, 600, 1800, 3600)
MAX_RECOVERY_CANDIDATES = 100


class DeletionDisposition(StrEnum):
    COMPLETED = "completed"
    PENDING = "accepted_pending"
    UNKNOWN = "unknown_or_unauthorized"
    ACCEPTANCE_FAILED = "intent_acceptance_failed"
    BLOCKED = "safe_cleanup_blocked"


class CoordinationState(StrEnum):
    READY = "ready"
    ACTIVE = "active"
    FAILED = "failed"


@dataclass(frozen=True)
class DeletionOutcome:
    disposition: DeletionDisposition
    error_code: str | None = None
    retry_metadata_saved: bool | None = None


@dataclass(frozen=True)
class DeletionRecoveryReport:
    selected: int
    completed: int
    pending: int
    blocked: int
    unknown: int


class MedicalDeletionCoordinator(Protocol):
    async def wait_until_idle(self, owner_id: str, record_id: str, document_id: str,
                              timeout_seconds: float) -> CoordinationState: ...


class MedicalProjectionCleanup(Protocol):
    async def delete_index(self, owner_id: str, record_id: str, document_id: str) -> None: ...


class UnavailableMedicalProjectionCleanup:
    """Fail closed while preserving an accepted durable intent if PG is unconfigured."""

    async def delete_index(self, owner_id: str, record_id: str, document_id: str) -> None:
        raise RuntimeError("Medical projection cleanup is unavailable")


class SafeMedicalFileCleanupError(Exception):
    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


class MedicalOperationRegistry:
    """Process-local cancellation barrier; durable repository guards remain authoritative."""

    def __init__(self, repository: MedicalRepository) -> None:
        self.repository = repository
        self._condition = asyncio.Condition()
        self._active: dict[tuple[str, str, str], dict[object, object]] = {}

    async def begin(self, owner_id: str, record_id: str, document_id: str,
                    cancel: Callable[[], object]) -> object | None:
        key = (owner_id, record_id, document_id)
        token = object()
        async with self._condition:
            source = self.repository.active_document(owner_id, document_id)
            if source is None or source.get("record_id") != record_id:
                return None
            self._active.setdefault(key, {})[token] = cancel
        return token

    async def finish(self, owner_id: str, record_id: str, document_id: str, token: object) -> None:
        key = (owner_id, record_id, document_id)
        async with self._condition:
            entries = self._active.get(key)
            if entries is not None:
                entries.pop(token, None)
                if not entries:
                    self._active.pop(key, None)
            self._condition.notify_all()

    @asynccontextmanager
    async def operation(self, owner_id: str, record_id: str, document_id: str, cancel):
        key = (owner_id, record_id, document_id)
        token = await self.begin(owner_id, record_id, document_id, cancel)
        if token is None:
            raise RuntimeError("Medical source is pending deletion or unavailable")
        try:
            yield
        finally:
            await self.finish(owner_id, record_id, document_id, token)

    async def wait_until_idle(self, owner_id: str, record_id: str, document_id: str,
                              timeout_seconds: float) -> CoordinationState:
        key = (owner_id, record_id, document_id)
        try:
            async with self._condition:
                cancel_callbacks = tuple(self._active.get(key, {}).values())
            for cancel in cancel_callbacks:
                result = cancel()
                if asyncio.iscoroutine(result):
                    await result
            async with self._condition:
                await asyncio.wait_for(self._condition.wait_for(lambda: key not in self._active), timeout_seconds)
            return CoordinationState.READY
        except TimeoutError:
            return CoordinationState.ACTIVE
        except asyncio.CancelledError:
            raise
        except Exception:
            return CoordinationState.FAILED


def unlink_medical_file_safely(storage_root: Path, storage_key: str) -> bool:
    """Unlink one persisted Medical key without following key-controlled symlinks.

    Returns False when the file is already absent. Root and key components are
    opened with no-follow semantics; an in-root symlink alias is rejected too.
    """
    if not STORAGE_KEY.fullmatch(storage_key):
        raise SafeMedicalFileCleanupError("unsafe_storage_path")
    owner_component, filename = storage_key.split("/", 1)
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    root_fd: int | None = None
    owner_fd: int | None = None
    try:
        try:
            root_fd = os.open(storage_root, directory_flags)
        except FileNotFoundError:
            return False
        except OSError as error:
            raise SafeMedicalFileCleanupError("unsafe_storage_path") from error
        if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
            raise SafeMedicalFileCleanupError("unsafe_storage_path")
        try:
            owner_fd = os.open(owner_component, directory_flags, dir_fd=root_fd)
        except FileNotFoundError:
            return False
        except OSError as error:
            raise SafeMedicalFileCleanupError("unsafe_storage_path") from error
        if not stat.S_ISDIR(os.fstat(owner_fd).st_mode):
            raise SafeMedicalFileCleanupError("unsafe_storage_path")
        try:
            target = os.stat(filename, dir_fd=owner_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(target.st_mode):
            raise SafeMedicalFileCleanupError("unsafe_storage_path")
        try:
            os.unlink(filename, dir_fd=owner_fd)
        except FileNotFoundError:
            return False
        except OSError as error:
            raise SafeMedicalFileCleanupError("file_cleanup_pending") from error
        return True
    finally:
        if owner_fd is not None:
            os.close(owner_fd)
        if root_fd is not None:
            os.close(root_fd)


@dataclass
class _LockEntry:
    lock: asyncio.Lock
    users: int = 0


class MedicalDeletionService:
    """Internal retryable deletion orchestration; not an HTTP or startup service."""

    def __init__(self, repository: MedicalRepository, projection_cleanup: MedicalProjectionCleanup,
                 storage: FileStorageService, coordinator: MedicalDeletionCoordinator, *,
                 coordination_timeout_seconds: float = 10.0,
                 clock=None) -> None:
        if coordination_timeout_seconds <= 0 or coordination_timeout_seconds > 60:
            raise ValueError("Medical deletion coordination timeout is outside the supported bound")
        if storage.root != storage.settings.data_dir / "medical_documents":
            raise ValueError("Medical deletion requires the dedicated Medical document storage namespace")
        if projection_cleanup is None or coordinator is None:
            raise ValueError("Medical deletion requires projection cleanup and operation coordination")
        self.repository = repository
        self.projection_cleanup = projection_cleanup
        self.storage = storage
        self.storage_root = storage.root
        self.coordinator = coordinator
        self.coordination_timeout_seconds = coordination_timeout_seconds
        self.clock = clock or (lambda: datetime.now(UTC))
        self._lock_guard = threading.Lock()
        self._locks: dict[tuple[int, str, str, str], _LockEntry] = {}

    @asynccontextmanager
    async def _document_lock(self, owner_id: str, record_id: str,
                             document_id: str) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        key = (id(loop), owner_id, record_id, document_id)
        with self._lock_guard:
            entry = self._locks.get(key)
            if entry is None:
                entry = _LockEntry(asyncio.Lock())
                self._locks[key] = entry
            entry.users += 1
        acquired = False
        try:
            await entry.lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                entry.lock.release()
            with self._lock_guard:
                entry.users -= 1
                if entry.users == 0 and self._locks.get(key) is entry:
                    del self._locks[key]

    async def delete_document(self, owner_id: str, record_id: str,
                              document_id: str) -> DeletionOutcome:
        """Accept (or replay) one authorized deletion and attempt its cleanup immediately."""
        async with self._document_lock(owner_id, record_id, document_id):
            try:
                active = self.repository.active_document(owner_id, document_id)
                if active is not None:
                    if active["record_id"] != record_id:
                        return DeletionOutcome(DeletionDisposition.UNKNOWN)
                    target = self.repository.accept_document_deletion(owner_id, record_id, document_id)
                else:
                    target = self.repository.deletion_target(owner_id, record_id, document_id)
                if target is None:
                    return DeletionOutcome(DeletionDisposition.UNKNOWN)
            except Exception:
                return DeletionOutcome(DeletionDisposition.ACCEPTANCE_FAILED)
            return await self._cleanup_accepted(target, explicit_retry=True)

    async def retry_pending(self, owner_id: str, record_id: str,
                            document_id: str) -> DeletionOutcome:
        """Owner-authorized explicit retry; bypasses only the automatic retry delay."""
        async with self._document_lock(owner_id, record_id, document_id):
            try:
                target = self.repository.deletion_target(owner_id, record_id, document_id)
            except Exception:
                return DeletionOutcome(DeletionDisposition.PENDING, "finalization_pending")
            if target is None:
                return DeletionOutcome(DeletionDisposition.UNKNOWN)
            return await self._cleanup_accepted(target, explicit_retry=True)

    async def recover_pending(self, *, limit: int = MAX_RECOVERY_CANDIDATES,
                              now: str | None = None) -> DeletionRecoveryReport:
        """Attempt one durable fair batch; each candidate is isolated from others."""
        bounded = min(max(limit, 1), MAX_RECOVERY_CANDIDATES)
        candidates = self.repository.pending_deletion_candidates(bounded, now=now)
        completed = pending = blocked = unknown = 0
        for candidate in candidates:
            try:
                async with self._document_lock(candidate["owner_id"], candidate["record_id"],
                                               candidate["document_id"]):
                    target = self.repository.deletion_target(candidate["owner_id"], candidate["record_id"],
                                                             candidate["document_id"])
                    if target is None:
                        outcome = DeletionOutcome(DeletionDisposition.UNKNOWN)
                    else:
                        outcome = await self._cleanup_accepted(target, explicit_retry=False)
            except asyncio.CancelledError:
                raise
            except Exception:
                outcome = DeletionOutcome(DeletionDisposition.PENDING, "finalization_pending")
            if outcome.disposition is DeletionDisposition.COMPLETED:
                completed += 1
            elif outcome.disposition is DeletionDisposition.BLOCKED:
                blocked += 1
            elif outcome.disposition is DeletionDisposition.UNKNOWN:
                unknown += 1
            else:
                pending += 1
        return DeletionRecoveryReport(len(candidates), completed, pending, blocked, unknown)

    async def _cleanup_accepted(self, accepted: dict, *, explicit_retry: bool) -> DeletionOutcome:
        owner_id = str(accepted["owner_id"])
        record_id = str(accepted["record_id"])
        document_id = str(accepted["document_id"])
        try:
            target = self.repository.deletion_target(owner_id, record_id, document_id)
        except Exception:
            return self._failed(owner_id, record_id, document_id, accepted, "finalization_pending")
        if target is None:
            return DeletionOutcome(DeletionDisposition.UNKNOWN)
        if not explicit_retry and not self._retry_is_due(target.get("deletion_next_attempt_at")):
            return DeletionOutcome(DeletionDisposition.PENDING, target.get("deletion_last_error_code"))

        stage_error = "active_execution_pending"
        try:
            state = await asyncio.wait_for(
                self.coordinator.wait_until_idle(owner_id, record_id, document_id,
                                                 self.coordination_timeout_seconds),
                timeout=self.coordination_timeout_seconds,
            )
            if state is not CoordinationState.READY:
                return self._failed(owner_id, record_id, document_id, target, "active_execution_pending")

            stage_error = "projection_cleanup_pending"
            # MedicalIndexingService sets current_owner_id and deletes the opaque
            # owner-scoped RAG projection; DELETE of an absent row is idempotent.
            await self.projection_cleanup.delete_index(owner_id, record_id, document_id)

            stage_error = "shared_storage_reference"
            if self.repository.has_other_storage_references(target["storage_key"], owner_id, document_id):
                return self._failed(owner_id, record_id, document_id, target, stage_error,
                                    disposition=DeletionDisposition.BLOCKED)

            stage_error = "unsafe_storage_path"
            try:
                unlink_medical_file_safely(self.storage_root, str(target["storage_key"]))
            except SafeMedicalFileCleanupError as error:
                code = error.error_code
                disposition = (DeletionDisposition.BLOCKED
                               if code == "unsafe_storage_path" else DeletionDisposition.PENDING)
                return self._failed(owner_id, record_id, document_id, target, code,
                                    disposition=disposition)

            stage_error = "finalization_pending"
            self.repository.finalize_document_deletion(owner_id, record_id, document_id)
            return DeletionOutcome(DeletionDisposition.COMPLETED)
        except asyncio.CancelledError:
            self._record_failure(owner_id, record_id, document_id, target, stage_error)
            raise
        except TimeoutError:
            return self._failed(owner_id, record_id, document_id, target, "active_execution_pending")
        except Exception:
            return self._failed(owner_id, record_id, document_id, target, stage_error,
                                disposition=(DeletionDisposition.BLOCKED
                                             if stage_error == "unsafe_storage_path"
                                             else DeletionDisposition.PENDING))

    def _retry_is_due(self, next_attempt_at: str | None) -> bool:
        if not next_attempt_at:
            return True
        try:
            return _validated_timestamp(str(next_attempt_at)) <= _validated_timestamp(self.clock().isoformat())
        except (TypeError, ValueError):
            return False

    def _failed(self, owner_id: str, record_id: str, document_id: str, target: dict,
                code: str, *, disposition: DeletionDisposition = DeletionDisposition.PENDING) -> DeletionOutcome:
        saved = self._record_failure(owner_id, record_id, document_id, target, code)
        return DeletionOutcome(disposition, code, saved)

    def _record_failure(self, owner_id: str, record_id: str, document_id: str,
                        target: dict, code: str) -> bool:
        try:
            attempt_count = int(target.get("deletion_attempt_count", 0)) + 1
            delay = DELETION_BACKOFF_SECONDS[min(attempt_count - 1, len(DELETION_BACKOFF_SECONDS) - 1)]
            attempted = _validated_timestamp(self.clock().isoformat())
            next_attempt = (datetime.fromisoformat(attempted) + timedelta(seconds=delay)).isoformat()
            return self.repository.record_deletion_attempt(
                owner_id, record_id, document_id, error_code=code,
                next_attempt_at=next_attempt, attempted_at=attempted,
            )
        except Exception:
            # The original pending intent is never cleared if retry metadata fails.
            return False
