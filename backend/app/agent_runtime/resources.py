"""Process-local fair scheduling and per-owner resource admission."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..config import Settings

current_inference_owner: ContextVar[str | None] = ContextVar("documind_inference_owner", default=None)
current_inference_request: ContextVar[str | None] = ContextVar("documind_inference_request", default=None)
current_background_budget: ContextVar["BackgroundCallBudget | None"] = ContextVar("documind_background_budget", default=None)
current_resource_cancellation: ContextVar[asyncio.Event | None] = ContextVar("documind_resource_cancellation", default=None)


class ResourceError(Exception):
    def __init__(self, code: str, message: str, status_code: int, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(slots=True)
class BackgroundCallBudget:
    """Per-job model call accounting for background work such as summaries."""

    max_model_calls: int
    max_input_tokens: int
    max_output_tokens: int
    cancellation: asyncio.Event
    model_calls: int = 0
    estimated_input_tokens: int = 0
    reserved_input_tokens: int = 0
    reserved_output_tokens: int = 0
    consumed_input_tokens: int = 0
    consumed_output_tokens: int = 0

    def reserve(self, estimated_input_tokens: int, output_tokens: int) -> None:
        if self.model_calls >= self.max_model_calls:
            raise ResourceError("execution_budget_exceeded", "The background workflow reached its model-call limit.", 429)
        if self.consumed_input_tokens + self.reserved_input_tokens + estimated_input_tokens > self.max_input_tokens:
            raise ResourceError("execution_budget_exceeded", "The background workflow reached its cumulative input budget.", 429)
        if self.consumed_output_tokens + self.reserved_output_tokens + output_tokens > self.max_output_tokens:
            raise ResourceError("execution_budget_exceeded", "The background workflow reached its cumulative output budget.", 429)
        self.model_calls += 1
        self.estimated_input_tokens += estimated_input_tokens
        self.reserved_input_tokens += estimated_input_tokens
        self.reserved_output_tokens += output_tokens

    def reconcile(self, estimated_input_tokens: int, output_reservation: int, actual_input: int | None, actual_output: int | None) -> None:
        self.reserved_input_tokens = max(0, self.reserved_input_tokens - estimated_input_tokens)
        self.reserved_output_tokens = max(0, self.reserved_output_tokens - output_reservation)
        self.consumed_input_tokens += max(estimated_input_tokens, actual_input or 0)
        self.consumed_output_tokens += output_reservation if actual_output is None else actual_output


@dataclass(frozen=True, slots=True)
class ResourcePolicy:
    context_tokens: int
    reserved_output_tokens: int
    context_safety_margin_percent: int
    max_cumulative_input_tokens: int
    max_cumulative_output_tokens: int
    max_model_calls: int
    max_tool_calls: int
    max_graph_steps: int
    max_retrieval_rounds: int
    max_reformulations: int
    request_deadline_seconds: float
    queue_wait_seconds: float
    generation_concurrency: int
    global_queue_capacity: int
    active_workflows_per_user: int
    queued_requests_per_user: int
    daily_request_quota: int
    daily_token_quota: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "ResourcePolicy":
        return cls(
            context_tokens=settings.ollama_context_length,
            reserved_output_tokens=settings.ollama_max_output_tokens,
            context_safety_margin_percent=settings.resource_context_safety_margin_percent,
            max_cumulative_input_tokens=settings.resource_max_cumulative_input_tokens,
            max_cumulative_output_tokens=settings.resource_max_cumulative_output_tokens,
            max_model_calls=settings.resource_max_model_calls,
            max_tool_calls=settings.resource_max_tool_calls,
            max_graph_steps=settings.resource_max_graph_steps,
            max_retrieval_rounds=settings.resource_max_retrieval_rounds,
            max_reformulations=settings.resource_max_reformulations,
            request_deadline_seconds=settings.ollama_timeout_seconds,
            queue_wait_seconds=settings.concurrency_wait_seconds,
            generation_concurrency=settings.ollama_max_concurrent_requests,
            global_queue_capacity=settings.resource_global_queue_capacity,
            active_workflows_per_user=settings.resource_per_user_active_workflows,
            queued_requests_per_user=settings.resource_per_user_queued_requests,
            daily_request_quota=settings.resource_daily_request_quota,
            daily_token_quota=settings.resource_daily_token_quota,
        )


@dataclass(slots=True)
class _Waiter:
    owner_id: str
    future: asyncio.Future["ResourceLease"]


class ResourceLease:
    def __init__(self, scheduler: "FairLimiter", owner_id: str) -> None:
        self._scheduler = scheduler
        self.owner_id = owner_id
        self._released = False

    async def release(self) -> None:
        if not self._released:
            self._released = True
            await self._scheduler.release(self.owner_id)


class FairLimiter:
    """FIFO round-robin admissions with independent global and owner ceilings."""

    def __init__(
        self,
        *,
        active_limit: int | None,
        active_per_owner: int,
        queue_limit: int,
        queue_per_owner: int,
        queue_timeout_seconds: float,
        busy_code: str,
        busy_status: int,
    ) -> None:
        self.active_limit = active_limit
        self.active_per_owner = active_per_owner
        self.queue_limit = queue_limit
        self.queue_per_owner = queue_per_owner
        self.queue_timeout_seconds = queue_timeout_seconds
        self.busy_code = busy_code
        self.busy_status = busy_status
        self._lock = asyncio.Lock()
        self._active_total = 0
        self._active_by_owner: dict[str, int] = {}
        self._queues: OrderedDict[str, deque[_Waiter]] = OrderedDict()

    @property
    def active_count(self) -> int:
        return self._active_total

    def queued_count(self, owner_id: str | None = None) -> int:
        if owner_id is None:
            return sum(len(items) for items in self._queues.values())
        return len(self._queues.get(owner_id, ()))

    def active_count_for_owner(self, owner_id: str) -> int:
        return self._active_by_owner.get(owner_id, 0)

    def would_queue(self, owner_id: str) -> bool:
        owner_active = self._active_by_owner.get(owner_id, 0)
        global_available = self.active_limit is None or self._active_total < self.active_limit
        return owner_active >= self.active_per_owner or not global_available or bool(self._queues.get(owner_id))

    async def acquire(self, owner_id: str, cancellation: asyncio.Event | None = None) -> tuple[ResourceLease, int]:
        owner_id = owner_id or "local-background"
        started = asyncio.get_running_loop().time()
        if cancellation is not None and cancellation.is_set():
            raise asyncio.CancelledError
        async with self._lock:
            if cancellation is not None and cancellation.is_set():
                raise asyncio.CancelledError
            # Existing waiters own any capacity that became available before this arrival.
            self._promote_locked()
            owner_active = self._active_by_owner.get(owner_id, 0)
            global_available = self.active_limit is None or self._active_total < self.active_limit
            if owner_active < self.active_per_owner and global_available and owner_id not in self._queues:
                self._active_total += 1
                self._active_by_owner[owner_id] = owner_active + 1
                return ResourceLease(self, owner_id), 0
            total_queued = self.queued_count()
            owner_queue = self._queues.get(owner_id)
            global_full = total_queued >= self.queue_limit
            owner_full = len(owner_queue or ()) >= self.queue_per_owner
            if global_full or owner_full:
                raise ResourceError(
                    "queue_capacity_exceeded" if global_full else "user_limit_reached",
                    "The local service is at capacity. Try again shortly.", 503 if global_full else 429,
                )
            future: asyncio.Future[ResourceLease] = asyncio.get_running_loop().create_future()
            self._queues.setdefault(owner_id, deque()).append(_Waiter(owner_id, future))
            self._promote_locked()

        cancel_task = asyncio.create_task(cancellation.wait()) if cancellation is not None else None
        lease: ResourceLease | None = None
        try:
            waiters: set[asyncio.Future[Any] | asyncio.Task[Any]] = {future}
            if cancel_task is not None:
                waiters.add(cancel_task)
            done, _ = await asyncio.wait(
                waiters, timeout=self.queue_timeout_seconds, return_when=asyncio.FIRST_COMPLETED,
            )
            waited_ms = round((asyncio.get_running_loop().time() - started) * 1000)
            if future in done:
                lease = future.result()
                if cancel_task is not None and cancellation is not None and cancellation.is_set():
                    await lease.release()
                    lease = None
                    raise asyncio.CancelledError
                return lease, waited_ms
            if cancel_task is not None and cancel_task in done and cancel_task.result():
                raise asyncio.CancelledError
            raise ResourceError("queue_timeout", "The request waited too long for local capacity.", 503)
        finally:
            if cancel_task is not None:
                cancel_task.cancel()
                await asyncio.gather(cancel_task, return_exceptions=True)
            if not future.done() or future.cancelled():
                async with self._lock:
                    self._remove_waiter_locked(owner_id, future)
                    self._promote_locked()
            elif lease is None:
                await future.result().release()

    async def release(self, owner_id: str) -> None:
        async with self._lock:
            count = self._active_by_owner.get(owner_id, 0)
            if count <= 1:
                self._active_by_owner.pop(owner_id, None)
            else:
                self._active_by_owner[owner_id] = count - 1
            self._active_total = max(0, self._active_total - 1)
            self._promote_locked()

    def _remove_waiter_locked(self, owner_id: str, future: asyncio.Future[ResourceLease]) -> None:
        queue = self._queues.get(owner_id)
        if not queue:
            return
        self._queues[owner_id] = deque(item for item in queue if item.future is not future)
        if not self._queues[owner_id]:
            self._queues.pop(owner_id, None)

    def _promote_locked(self) -> None:
        while self._queues and (self.active_limit is None or self._active_total < self.active_limit):
            promoted = False
            for owner_id in tuple(self._queues):
                if self._active_by_owner.get(owner_id, 0) >= self.active_per_owner:
                    continue
                queue = self._queues.get(owner_id)
                while queue and (queue[0].future.cancelled() or queue[0].future.done()):
                    queue.popleft()
                if not queue:
                    self._queues.pop(owner_id, None)
                    continue
                waiter = queue.popleft()
                if queue:
                    self._queues.move_to_end(owner_id)
                else:
                    self._queues.pop(owner_id, None)
                self._active_total += 1
                self._active_by_owner[owner_id] = self._active_by_owner.get(owner_id, 0) + 1
                waiter.future.set_result(ResourceLease(self, owner_id))
                promoted = True
                break
            if not promoted:
                return


@dataclass(slots=True)
class _DailyUsage:
    day: date
    requests: int = 0
    consumed_tokens: int = 0
    reserved_tokens: int = 0
    request_ids: set[str] | None = None
    request_status: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if self.request_ids is None:
            self.request_ids = set()
        if self.request_status is None:
            self.request_status = {}


class ProcessQuotaLedger:
    """Atomic UTC-day quotas; durable request usage remains in conversations.sqlite3."""

    def __init__(self, policy: ResourcePolicy) -> None:
        self.policy = policy
        self._lock = asyncio.Lock()
        self._usage: dict[str, _DailyUsage] = {}
        self._token_reservations: dict[str, tuple[str, int]] = {}

    async def reserve_request(self, owner_id: str, request_id: str) -> None:
        async with self._lock:
            row = self._row(owner_id)
            if request_id in (row.request_ids or set()):
                return
            if row.requests >= self.policy.daily_request_quota:
                raise ResourceError("user_limit_reached", "Your local request allowance for today has been reached.", 429)
            row.requests += 1
            assert row.request_ids is not None
            row.request_ids.add(request_id)
            assert row.request_status is not None
            row.request_status[request_id] = "admitted"

    async def reserve_tokens(self, owner_id: str, request_id: str, reservation_id: str, estimated_input: int, output_cap: int) -> None:
        amount = max(0, estimated_input) + max(0, output_cap)
        async with self._lock:
            row = self._row(owner_id)
            prior = self._token_reservations.get(reservation_id)
            if prior is not None:
                return
            if row.consumed_tokens + row.reserved_tokens + amount > self.policy.daily_token_quota:
                raise ResourceError("user_limit_reached", "Your local token allowance for today would be exceeded.", 429)
            row.reserved_tokens += amount
            self._token_reservations[reservation_id] = (owner_id, amount)

    async def reconcile_tokens(
        self,
        reservation_id: str,
        actual_input: int | None,
        actual_output: int | None,
    ) -> None:
        async with self._lock:
            reservation = self._token_reservations.pop(reservation_id, None)
            if reservation is None:
                return
            owner_id, reserved = reservation
            row = self._row(owner_id)
            row.reserved_tokens = max(0, row.reserved_tokens - reserved)
            used = reserved if actual_input is None or actual_output is None else actual_input + actual_output
            row.consumed_tokens += used

    async def finalize_request(self, owner_id: str, request_id: str, status: str) -> None:
        async with self._lock:
            row = self._row(owner_id)
            assert row.request_status is not None
            if row.request_status.get(request_id) == "admitted":
                row.request_status[request_id] = status

    async def snapshot(self, owner_id: str) -> dict[str, int | str]:
        async with self._lock:
            row = self._row(owner_id)
            return {
                "window": "utc_day",
                "requests_used": row.requests,
                "requests_limit": self.policy.daily_request_quota,
                "tokens_consumed": row.consumed_tokens,
                "tokens_reserved": row.reserved_tokens,
                "tokens_limit": self.policy.daily_token_quota,
            }

    def _row(self, owner_id: str) -> _DailyUsage:
        today = datetime.now(UTC).date()
        current = self._usage.get(owner_id)
        if current is None or current.day != today:
            current = _DailyUsage(today)
            self._usage[owner_id] = current
            self._token_reservations = {
                key: value for key, value in self._token_reservations.items() if value[0] != owner_id
            }
        return current


class DurableQuotaLedger:
    """SQLite-backed quota accounting, independent of conversation lifetime."""

    def __init__(self, policy: ResourcePolicy, repository: Any) -> None:
        self.policy = policy
        self.repository = repository

    @staticmethod
    def _window_start() -> datetime:
        current = datetime.now(UTC)
        return current.replace(hour=0, minute=0, second=0, microsecond=0)

    async def reserve_request(self, owner_id: str, request_id: str) -> None:
        result = await asyncio.to_thread(
            self.repository.reserve_quota_request, owner_id, request_id, self._window_start(),
            self.policy.daily_request_quota,
        )
        if result == "exceeded":
            raise ResourceError("user_limit_reached", "Your local request allowance for today has been reached.", 429)

    async def reserve_tokens(self, owner_id: str, request_id: str, reservation_id: str,
                             estimated_input: int, output_cap: int) -> None:
        result = await asyncio.to_thread(
            self.repository.reserve_quota_tokens, owner_id, request_id, reservation_id,
            estimated_input, output_cap, self.policy.daily_token_quota,
        )
        if result == "exceeded":
            raise ResourceError("user_limit_reached", "Your local token allowance for today would be exceeded.", 429)
        if result in {"conflict", "request_unavailable"}:
            raise ResourceError("quota_reservation_conflict", "This execution can no longer reserve local model capacity.", 409)

    async def reconcile_tokens(self, reservation_id: str, actual_input: int | None, actual_output: int | None) -> None:
        await asyncio.to_thread(self.repository.reconcile_quota_tokens, reservation_id, actual_input, actual_output)

    async def finalize_request(self, owner_id: str, request_id: str, status: str) -> None:
        if status not in {"completed", "cancelled", "failed", "interrupted"}:
            status = "failed"
        await asyncio.to_thread(self.repository.finalize_quota_request, owner_id, request_id, status)

    async def recover_interrupted(self) -> int:
        # Startup implies the prior single-process runtime has ended; every
        # still-admitted request belongs to that interrupted process.
        cutoff = datetime.now(UTC) + timedelta(seconds=1)
        return await asyncio.to_thread(self.repository.recover_quota_requests, cutoff)

    async def snapshot(self, owner_id: str) -> dict[str, int | str]:
        window = await asyncio.to_thread(self.repository.quota_snapshot, owner_id, self._window_start())
        return {
            **window,
            "requests_limit": self.policy.daily_request_quota,
            "tokens_limit": self.policy.daily_token_quota,
        }


class ResourceController:
    """One per-app-process controller for workflows, local inference, and quotas."""

    def __init__(self, settings: Settings, quota_repository: Any | None = None) -> None:
        self.policy = ResourcePolicy.from_settings(settings)
        self.workflows = FairLimiter(
            active_limit=None,
            active_per_owner=self.policy.active_workflows_per_user,
            queue_limit=self.policy.global_queue_capacity,
            queue_per_owner=self.policy.queued_requests_per_user,
            queue_timeout_seconds=self.policy.queue_wait_seconds,
            busy_code="user_limit_reached",
            busy_status=429,
        )
        self.inference = FairLimiter(
            active_limit=self.policy.generation_concurrency,
            active_per_owner=max(1, self.policy.generation_concurrency),
            queue_limit=self.policy.global_queue_capacity,
            queue_per_owner=self.policy.queued_requests_per_user,
            queue_timeout_seconds=self.policy.queue_wait_seconds,
            busy_code="queue_capacity_exceeded",
            busy_status=503,
        )
        self.quotas = DurableQuotaLedger(self.policy, quota_repository) if quota_repository is not None else ProcessQuotaLedger(self.policy)

    async def snapshot(self, owner_id: str) -> dict[str, Any]:
        quota = await self.quotas.snapshot(owner_id)
        return {
            **quota,
            "active_generation_calls": self.inference.active_count,
            "queued_generation_calls": self.inference.queued_count(owner_id),
            "active_workflows": self.workflows.active_count_for_owner(owner_id),
            "queued_workflows": self.workflows.queued_count(owner_id),
        }
