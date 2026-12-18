import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from app.agent_runtime.resources import DurableQuotaLedger, ResourceError, ResourcePolicy
from app.conversations.repository import ConversationRepository
from runtime_test_helpers import make_test_settings


def make_ledger(path, *, requests=100, tokens=50000):
    repository = ConversationRepository(path)
    repository.initialize()
    return repository, DurableQuotaLedger(
        ResourcePolicy.from_settings(make_test_settings(
            resource_daily_request_quota=requests, resource_daily_token_quota=tokens,
        )),
        repository,
    )


def test_migration_002_can_be_applied_rolled_back_and_reapplied(tmp_path):
    repository = ConversationRepository(tmp_path / "conversations.sqlite3")
    repository.initialize()
    repository.ensure_owner("synthetic-owner")
    conversation = {"id": "pre-quota", "title": "Synthetic preserved", "nodes": {}, "rootMessageIds": [], "selectedRootId": None}
    repository.save("synthetic-owner", "general", {"conversation": conversation, "preferences": {}, "selected_document_ids": []})
    with repository.connect() as db:
        assert db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()[-1][0] == 2
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {
            "quota_windows", "quota_requests", "quota_reservations",
        }
    # A destructive down migration is exercised only against this disposable fixture.
    # Resolve the checked-in migration relative to the repository module, not the test database.
    from pathlib import Path
    down_sql = Path(__file__).parents[1] / "app" / "conversations" / "migrations" / "002_durable_quota_ledger.down.sql"
    with repository.connect() as db:
        db.executescript(down_sql.read_text(encoding="utf-8"))
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=2").fetchone() is None
    repository.initialize()
    with repository.connect() as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quota_reservations'").fetchone()
    assert repository.get("synthetic-owner", "general", "pre-quota")["title"] == "Synthetic preserved"


def test_concurrent_request_admission_is_atomic_and_idempotent(tmp_path, monkeypatch):
    repository, ledger = make_ledger(tmp_path / "conversations.sqlite3", requests=1)
    start = datetime(2026, 12, 12, tzinfo=UTC)
    monkeypatch.setattr(ledger, "_window_start", lambda: start)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: repository.reserve_quota_request("owner-a", "exec-1", start, 1), range(2)))
    assert sorted(results) == ["duplicate", "reserved"]
    assert repository.reserve_quota_request("owner-a", "exec-2", start, 1) == "exceeded"
    assert asyncio.run(ledger.snapshot("owner-a"))["requests_used"] == 1


@pytest.mark.asyncio
async def test_concurrent_token_reservations_enforce_limit_atomically(tmp_path):
    repository, ledger = make_ledger(tmp_path / "conversations.sqlite3", tokens=1024)
    await ledger.reserve_request("owner-a", "exec-1")

    async def reserve(reservation_id):
        try:
            await ledger.reserve_tokens("owner-a", "exec-1", reservation_id, 700, 0)
            return "reserved"
        except ResourceError as exc:
            return exc.code

    assert sorted(await asyncio.gather(reserve("call-a"), reserve("call-b"))) == ["reserved", "user_limit_reached"]
    usage = await ledger.snapshot("owner-a")
    assert usage["tokens_reserved"] == 700


@pytest.mark.asyncio
async def test_actual_and_estimated_usage_reconcile_once_and_survive_restart(tmp_path):
    path = tmp_path / "conversations.sqlite3"
    repository, ledger = make_ledger(path)
    await ledger.reserve_request("owner-a", "exec-1")
    await ledger.reserve_tokens("owner-a", "exec-1", "call-actual", 120, 80)
    await ledger.reconcile_tokens("call-actual", 90, 25)
    await ledger.reconcile_tokens("call-actual", 1, 1)
    await ledger.reserve_tokens("owner-a", "exec-1", "call-estimated", 40, 30)
    await ledger.reconcile_tokens("call-estimated", None, 30)
    await ledger.finalize_request("owner-a", "exec-1", "completed")

    restarted_repo, restarted = make_ledger(path)
    assert await restarted.snapshot("owner-a") == {
        "window": "utc_day", "requests_used": 1, "requests_limit": 100,
        "tokens_consumed": 185, "tokens_reserved": 0, "tokens_limit": 50000,
    }
    with restarted_repo.connect() as db:
        row = db.execute("SELECT status,actual_input_tokens,actual_output_tokens,charged_tokens FROM quota_reservations WHERE reservation_id='call-actual'").fetchone()
        assert tuple(row) == ("reconciled", 90, 25, 115)
        assert db.execute("SELECT status FROM quota_requests WHERE request_id='exec-1'").fetchone()[0] == "completed"


@pytest.mark.asyncio
async def test_quota_is_independent_of_conversation_deletion_and_owner_scoped(tmp_path):
    repository, ledger = make_ledger(tmp_path / "conversations.sqlite3")
    for owner in ("owner-a", "owner-b"):
        repository.ensure_owner(owner)
    repository.save("owner-a", "general", {
        "conversation": {"id": "synthetic-conversation", "title": "Synthetic", "nodes": {}},
        "preferences": {}, "selected_document_ids": [],
    })
    await ledger.reserve_request("owner-a", "exec-a")
    await ledger.reserve_tokens("owner-a", "exec-a", "call-a", 10, 4)
    await ledger.reconcile_tokens("call-a", 8, 2)
    await ledger.finalize_request("owner-a", "exec-a", "completed")
    assert repository.delete("owner-a", "general", "synthetic-conversation")
    assert (await ledger.snapshot("owner-a"))["tokens_consumed"] == 10
    assert (await ledger.snapshot("owner-b"))["requests_used"] == 0


def test_cancelled_execution_keeps_completed_usage_and_recovers_pending_reservation(tmp_path):
    repository, _ = make_ledger(tmp_path / "conversations.sqlite3")
    now = datetime.now(UTC)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    repository.reserve_quota_request("owner-a", "exec-cancelled", start, 100)
    repository.reserve_quota_tokens("owner-a", "exec-cancelled", "call-finished", 100, 50, 50000)
    repository.reconcile_quota_tokens("call-finished", 80, 10)
    repository.reserve_quota_tokens("owner-a", "exec-cancelled", "call-partial", 20, 10, 50000)
    repository.finalize_quota_request("owner-a", "exec-cancelled", "cancelled")
    stale = now - timedelta(minutes=10)
    with repository.connect() as db:
        db.execute("UPDATE quota_requests SET updated_at=? WHERE request_id='exec-cancelled'", (stale.isoformat(timespec="seconds"),))
    assert repository.recover_quota_requests(now - timedelta(minutes=5)) == 1
    snapshot = repository.quota_snapshot("owner-a", start)
    assert snapshot["tokens_consumed"] == 120
    assert snapshot["tokens_reserved"] == 0
    with repository.connect() as db:
        assert db.execute("SELECT status FROM quota_requests WHERE request_id='exec-cancelled'").fetchone()[0] == "cancelled"


def test_utc_quota_windows_roll_over_without_resetting_prior_window(tmp_path):
    repository, _ = make_ledger(tmp_path / "conversations.sqlite3", requests=1)
    first = datetime(2026, 12, 12, tzinfo=UTC)
    next_day = first + timedelta(days=1)
    assert repository.reserve_quota_request("owner-a", "exec-day-one", first, 1) == "reserved"
    assert repository.reserve_quota_request("owner-a", "exec-day-two", next_day, 1) == "reserved"
    assert repository.quota_snapshot("owner-a", first)["requests_used"] == 1
    assert repository.quota_snapshot("owner-a", next_day)["requests_used"] == 1


def test_stale_interrupted_reservations_are_charged_conservatively(tmp_path):
    repository, _ = make_ledger(tmp_path / "conversations.sqlite3")
    now = datetime.now(UTC)
    repository.reserve_quota_request("owner-a", "exec-crashed", now.replace(hour=0, minute=0, second=0, microsecond=0), 100)
    repository.reserve_quota_tokens("owner-a", "exec-crashed", "call-crashed", 200, 50, 50000)
    stale = now - timedelta(minutes=10)
    with repository.connect() as db:
        db.execute("UPDATE quota_requests SET updated_at=? WHERE request_id='exec-crashed'", (stale.isoformat(timespec="seconds"),))
    assert repository.recover_quota_requests(now - timedelta(minutes=5)) == 1
    with repository.connect() as db:
        assert db.execute("SELECT status FROM quota_requests WHERE request_id='exec-crashed'").fetchone()[0] == "interrupted"
        row = db.execute("SELECT status,charged_tokens FROM quota_reservations WHERE reservation_id='call-crashed'").fetchone()
        assert tuple(row) == ("interrupted", 250)
    assert repository.quota_snapshot("owner-a", now.replace(hour=0, minute=0, second=0, microsecond=0))["tokens_reserved"] == 0
    assert repository.quota_snapshot("owner-a", now.replace(hour=0, minute=0, second=0, microsecond=0))["tokens_consumed"] == 250


@pytest.mark.asyncio
async def test_startup_recovers_recent_admitted_request_without_refunding_reserved_tokens(tmp_path):
    repository, ledger = make_ledger(tmp_path / "conversations.sqlite3")
    await ledger.reserve_request("owner-a", "exec-recent-crash")
    await ledger.reserve_tokens("owner-a", "exec-recent-crash", "call-recent-crash", 240, 80)

    assert await ledger.recover_interrupted() == 1

    assert (await ledger.snapshot("owner-a"))["tokens_consumed"] == 320
    assert (await ledger.snapshot("owner-a"))["tokens_reserved"] == 0
    with repository.connect() as db:
        assert db.execute("SELECT status FROM quota_requests WHERE request_id='exec-recent-crash'").fetchone()[0] == "interrupted"
        assert db.execute("SELECT status FROM quota_reservations WHERE reservation_id='call-recent-crash'").fetchone()[0] == "interrupted"
