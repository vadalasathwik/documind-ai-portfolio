import json
from concurrent.futures import ThreadPoolExecutor

import pytest
import httpx

from app.conversations.repository import ConversationRepository
from app.conversations.schemas import ConversationWrite
from app.main import create_app
from runtime_test_helpers import TEST_OWNER_ID, authenticate_test_client, make_test_settings


def tree(conversation_id: str = "conv-a") -> dict:
    user = {"id": "m1", "parentId": None, "conversationId": conversation_id, "role": "user", "content": "What changed?", "createdAt": "2026-12-10T00:00:00Z", "childIds": ["a1", "a2"], "selectedChildId": "a1"}
    answer = {"id": "a1", "parentId": "m1", "conversationId": conversation_id, "role": "assistant", "content": "The policy changed.", "createdAt": "2026-12-10T00:00:01Z", "childIds": [], "selectedChildId": None, "rag": {"citations": [{"document_id": "doc-synthetic"}]}}
    branch = {"id": "a2", "parentId": "m1", "conversationId": conversation_id, "role": "assistant", "content": "Alternate answer.", "createdAt": "2026-12-10T00:00:02Z", "childIds": [], "selectedChildId": None}
    return {"id": conversation_id, "title": "Policy changes", "nodes": {"m1": user, "a1": answer, "a2": branch}, "rootMessageIds": ["m1"], "selectedRootId": "m1"}


@pytest.fixture
def repo(tmp_path):
    instance = ConversationRepository(tmp_path / "conversations.sqlite3")
    instance.initialize()
    instance.ensure_owner(TEST_OWNER_ID, "Synthetic tester")
    return instance


def test_versioned_schema_round_trips_branches_preferences_and_sources(repo):
    payload = {"assistant": "document", "conversation": tree(), "preferences": {"mode": "auto", "strategy": "hybrid", "topK": 4}, "selected_document_ids": ["doc-synthetic"], "draft": "follow up"}
    validated = ConversationWrite.model_validate(payload)
    repo.save(TEST_OWNER_ID, "document", validated.model_dump())
    restored = repo.get(TEST_OWNER_ID, "document", "conv-a")
    assert restored["conversation"] == payload["conversation"]
    assert restored["selected_document_ids"] == ["doc-synthetic"]
    assert restored["preferences"]["mode"] == "auto"
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM message_branches").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM citations").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM conversation_preferences").fetchone()[0] == 1


def test_search_pagination_and_assistant_scope(repo):
    repo.save(TEST_OWNER_ID, "general", {"conversation": tree(), "preferences": {}, "selected_document_ids": []})
    repo.save(TEST_OWNER_ID, "document", {"conversation": tree("conv-b"), "preferences": {}, "selected_document_ids": []})
    assert repo.list(TEST_OWNER_ID, "general", "policy", 0, 1)[1] == 1
    assert repo.list(TEST_OWNER_ID, "document", "nothing", 0, 1)[1] == 0
    assert repo.get(TEST_OWNER_ID, "general", "conv-b") is None


def test_active_branch_drops_unanswered_user_after_stopped_empty_response(repo):
    value = tree("stopped-turn")
    value["nodes"]["m1"]["childIds"] = ["a1"]
    value["nodes"]["m1"]["selectedChildId"] = "a1"
    value["nodes"]["a1"].update({"content": "", "state": "stopped", "childIds": ["u2"], "selectedChildId": "u2"})
    value["nodes"]["u2"] = {
        "id": "u2", "parentId": "a1", "conversationId": "stopped-turn", "role": "user",
        "content": "Next request", "createdAt": "2026-12-12T00:00:00Z", "childIds": [], "selectedChildId": None,
    }
    repo.save(TEST_OWNER_ID, "general", {"conversation": value, "preferences": {}, "selected_document_ids": []})

    resolved = repo.resolve_active_branch(TEST_OWNER_ID, "general", "stopped-turn", "u2", include_target_user=True)

    assert resolved == ([{"role": "user", "content": "Next request"}], [])


def test_request_idempotency_and_explicit_delete_cascades_owned_rows(repo):
    payload = {"conversation": tree(), "preferences": {}, "selected_document_ids": ["unrelated-doc"]}
    first = repo.save(TEST_OWNER_ID, "document", payload, "request-once")
    changed = {"conversation": {**tree(), "title": "Should not duplicate"}, "preferences": {}, "selected_document_ids": []}
    second = repo.save(TEST_OWNER_ID, "document", changed, "request-once")
    assert second["title"] == first["title"]
    assert repo.delete(TEST_OWNER_ID, "document", "conv-a")
    assert repo.get(TEST_OWNER_ID, "document", "conv-a") is None
    # Conversation storage has references only; uploaded document metadata is a separate DB.
    assert not repo.delete(TEST_OWNER_ID, "document", "conv-a")


def test_concurrent_import_retries_are_atomic_and_skip_existing_conversation(repo):
    payload = {"assistant": "general", "conversation": tree("atomic-import"), "preferences": {}, "selected_document_ids": []}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: repo.import_batch(TEST_OWNER_ID, "browser-atomic-import", [("general", payload)]), range(2)))
    assert sorted(results) == [(1, False), (1, True)]
    assert repo.list(TEST_OWNER_ID, "general", "", 0, 10)[1] == 1
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM import_records WHERE import_key='browser-atomic-import'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id='atomic-import'").fetchone()[0] == 3


def test_restart_marks_active_generation_interrupted_without_restarting(repo):
    payload = {"conversation": tree(), "preferences": {}, "selected_document_ids": [], "status": "streaming"}
    repo.save(TEST_OWNER_ID, "general", payload)
    restarted = ConversationRepository(repo.path)
    restarted.initialize()
    restored = restarted.get(TEST_OWNER_ID, "general", "conv-a")
    assert restored["status"] == "interrupted"
    assert all(node.get("state") != "streaming" for node in restored["conversation"]["nodes"].values())


def test_invalid_parent_is_rejected_before_storage(repo):
    value = tree()
    value["nodes"]["a1"]["parentId"] = "missing"
    with pytest.raises(ValueError):
        ConversationWrite.model_validate({"assistant": "general", "conversation": value})
    assert repo.list(TEST_OWNER_ID, "general", "", 0, 10)[1] == 0


def test_existing_document_schema_fixture_is_not_reset(tmp_path):
    path = tmp_path / "documents.sqlite3"
    import sqlite3
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE documents(id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO documents VALUES('synthetic-preserved')")
    conversation_db = ConversationRepository(tmp_path / "conversations.sqlite3")
    conversation_db.initialize()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT id FROM documents").fetchone()[0] == "synthetic-preserved"


def test_usage_stores_reported_values_and_leaves_missing_provider_counts_null(repo):
    repo.save(TEST_OWNER_ID, "general", {"conversation": tree(), "preferences": {}, "selected_document_ids": []})
    repo.record_usage(TEST_OWNER_ID, "general", "conv-a", "request-1", {"actual_input_tokens": 12, "actual_output_tokens": None, "model_calls": 1})
    repo.record_usage(TEST_OWNER_ID, "general", "conv-a", "request-1", {"actual_input_tokens": 99})
    with repo.connect() as db:
        rows = db.execute("SELECT request_id,metrics_json FROM usage_records").fetchall()
    assert len(rows) == 1
    assert json.loads(rows[0]["metrics_json"]) == {"actual_input_tokens": 12, "actual_output_tokens": None, "model_calls": 1}


@pytest.mark.asyncio
async def test_explicit_browser_import_is_idempotent_and_does_not_overwrite_existing(repo, tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime"))
    app.state.conversation_repository = repo
    legacy = tree()
    payload = {"import_key": "browser-import-123", "general": [legacy], "document": [], "general_active_id": "conv-a"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        async with app.router.lifespan_context(app):
            headers = await authenticate_test_client(client, app)
            first = await client.post("/api/conversations/import", headers=headers, json=payload)
            changed = {**legacy, "title": "Stale browser copy"}
            second = await client.post("/api/conversations/import", headers=headers, json={**payload, "general": [changed]})
            stored = await client.get("/api/conversations/general/conv-a", headers=headers)
            account = app.state.auth_repository.account_by_username("synthetic-user")
            assert account and repo.delete(account["id"], "general", "conv-a")
            recovered = await client.post("/api/conversations/import", headers=headers, json=payload)
            restored = await client.get("/api/conversations/general/conv-a", headers=headers)
    assert first.json() == {"imported": 1, "already_imported": False, "discarded_source_selection_count": 0}
    assert second.json() == {"imported": 1, "already_imported": True, "discarded_source_selection_count": 0}
    assert stored.json()["conversation"]["title"] == "Policy changes"
    assert recovered.json() == {"imported": 1, "already_imported": True, "discarded_source_selection_count": 0}
    assert restored.status_code == 200
    assert restored.json()["conversation"]["title"] == "Policy changes"


@pytest.mark.asyncio
async def test_conversation_api_enforces_world_and_path_id_scope(repo, tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime"))
    app.state.conversation_repository = repo
    payload = {"assistant": "general", "conversation": tree(), "preferences": {}, "selected_document_ids": []}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        async with app.router.lifespan_context(app):
            headers = await authenticate_test_client(client, app)
            invalid = await client.put("/api/conversations/document/conv-a", headers=headers, json=payload)
            missing = await client.get("/api/conversations/document/conv-a", headers=headers)
    assert invalid.status_code == 422
    assert missing.status_code == 404
