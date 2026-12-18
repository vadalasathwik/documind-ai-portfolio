import asyncio

import pytest

from app.agent_runtime.resources import (
    BackgroundCallBudget,
    FairLimiter,
    ProcessQuotaLedger,
    ResourceError,
    ResourcePolicy,
)
from runtime_test_helpers import make_test_settings


def test_resource_settings_keep_default_context_and_output_limits() -> None:
    settings = make_test_settings()
    assert settings.ollama_context_length == 4096
    assert settings.ollama_max_output_tokens == 1024
    assert settings.ollama_max_concurrent_requests == 1
    assert settings.resource_context_safety_margin_percent == 8


@pytest.mark.asyncio
async def test_limiter_promotes_waiters_and_releases_exactly_once() -> None:
    limiter = FairLimiter(active_limit=1, active_per_owner=1, queue_limit=3, queue_per_owner=2,
                          queue_timeout_seconds=0.5, busy_code="busy", busy_status=503)
    first, _ = await limiter.acquire("one")
    second_task = asyncio.create_task(limiter.acquire("two"))
    await asyncio.sleep(0)
    assert limiter.queued_count() == 1
    await first.release()
    second, waited = await second_task
    assert waited >= 0
    assert limiter.active_count == 1
    await second.release()
    await second.release()
    assert limiter.active_count == 0


@pytest.mark.asyncio
async def test_limiter_bounds_global_and_per_owner_queues() -> None:
    limiter = FairLimiter(active_limit=1, active_per_owner=1, queue_limit=1, queue_per_owner=1,
                          queue_timeout_seconds=0.5, busy_code="busy", busy_status=503)
    active, _ = await limiter.acquire("one")
    queued = asyncio.create_task(limiter.acquire("two"))
    await asyncio.sleep(0)
    with pytest.raises(ResourceError) as global_full:
        await limiter.acquire("three")
    assert global_full.value.status_code == 503
    assert global_full.value.retry_after is None
    await active.release()
    promoted, _ = await queued
    await promoted.release()

    limiter = FairLimiter(active_limit=1, active_per_owner=1, queue_limit=2, queue_per_owner=1,
                          queue_timeout_seconds=0.5, busy_code="busy", busy_status=503)
    active, _ = await limiter.acquire("same")
    queued = asyncio.create_task(limiter.acquire("same"))
    await asyncio.sleep(0)
    with pytest.raises(ResourceError) as owner_full:
        await limiter.acquire("same")
    assert owner_full.value.status_code == 429
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    await active.release()
    assert limiter.queued_count() == 0


@pytest.mark.asyncio
async def test_limiter_cancellation_and_timeout_release_waiter_capacity() -> None:
    limiter = FairLimiter(active_limit=1, active_per_owner=1, queue_limit=2, queue_per_owner=2,
                          queue_timeout_seconds=0.02, busy_code="busy", busy_status=503)
    active, _ = await limiter.acquire("owner")
    cancellation = asyncio.Event()
    waiting = asyncio.create_task(limiter.acquire("other", cancellation))
    await asyncio.sleep(0)
    cancellation.set()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert limiter.queued_count() == 0
    with pytest.raises(ResourceError, match="waited too long"):
        await limiter.acquire("timeout")
    assert limiter.queued_count() == 0
    await active.release()
    assert limiter.active_count == 0


@pytest.mark.asyncio
async def test_daily_quota_reservations_are_atomic_and_reconcile_provider_usage() -> None:
    policy = ResourcePolicy.from_settings(make_test_settings(resource_daily_request_quota=1, resource_daily_token_quota=1024))
    ledger = ProcessQuotaLedger(policy)
    await asyncio.gather(ledger.reserve_request("owner", "same-request"), ledger.reserve_request("owner", "same-request"))
    with pytest.raises(ResourceError):
        await ledger.reserve_request("owner", "second-request")
    await ledger.reserve_tokens("owner", "same-request", "call-1", 500, 200)
    with pytest.raises(ResourceError):
        await ledger.reserve_tokens("owner", "same-request", "call-2", 200, 200)
    snapshot = await ledger.snapshot("owner")
    assert snapshot["tokens_reserved"] == 700
    await ledger.reconcile_tokens("call-1", 400, 100)
    snapshot = await ledger.snapshot("owner")
    assert snapshot["tokens_reserved"] == 0
    assert snapshot["tokens_consumed"] == 500


@pytest.mark.asyncio
async def test_process_quota_ledger_records_terminal_request_status() -> None:
    policy = ResourcePolicy.from_settings(make_test_settings())
    ledger = ProcessQuotaLedger(policy)
    await ledger.reserve_request("owner", "request-1")
    await ledger.finalize_request("owner", "request-1", "cancelled")
    assert ledger._row("owner").request_status["request-1"] == "cancelled"


def test_background_call_budget_enforces_cumulative_input_output_and_calls() -> None:
    budget = BackgroundCallBudget(1, 100, 40, asyncio.Event())
    budget.reserve(80, 40)
    with pytest.raises(ResourceError):
        budget.reserve(1, 1)
    budget.reconcile(80, 40, 75, 20)
    assert budget.consumed_input_tokens == 80
    assert budget.consumed_output_tokens == 20
