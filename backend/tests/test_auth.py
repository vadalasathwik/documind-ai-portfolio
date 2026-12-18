"""Synthetic account, session, CSRF, and two-owner isolation tests."""

import httpx
import pytest
from datetime import UTC, datetime, timedelta

from app.auth import AuthRepository
from app.main import create_app
from runtime_test_helpers import make_test_settings


@pytest.mark.asyncio
async def test_registration_login_session_cookie_and_logout(tmp_path):
    settings = make_test_settings(data_dir=tmp_path / "runtime")
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            response = await client.post("/api/auth/register", headers=headers,
                                         json={"username": "synthetic-a", "password": "synthetic-password-123"})
            assert response.status_code == 200
            cookie = response.headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=43200" in cookie
            csrf = response.json()["csrf_token"]
            token = client.cookies.get("documind_session")
            assert token and len(token) > 32
            auth_db = AuthRepository(settings.data_dir / "auth.sqlite3")
            with auth_db.connect() as db:
                saved = db.execute("SELECT token_hash FROM auth_sessions").fetchone()[0]
                password_hash = db.execute("SELECT password_hash FROM accounts").fetchone()[0]
            import hashlib
            assert saved == hashlib.sha256(token.encode()).hexdigest()
            assert token not in saved
            assert password_hash.startswith("$argon2id$")
            session = await client.get("/api/auth/session", headers=headers)
            assert session.json()["authenticated"] is True
            assert session.json()["user"]["username"] == "synthetic-a"
            no_csrf = await client.post("/api/conversations/import", headers={**headers}, json={"import_key": "synthetic-import"})
            assert no_csrf.status_code == 403
            logout = await client.post("/api/auth/logout", headers={**headers, "X-DocuMind-CSRF": csrf})
            assert logout.status_code == 204
            assert client.cookies.get("documind_session") is None
            protected = await client.get("/api/conversations?assistant=general", headers=headers)
            assert protected.status_code == 401


@pytest.mark.asyncio
async def test_auth_requires_local_origin_and_runtime_identity(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime"))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            assert (await client.post("/api/auth/register", json={"username": "synthetic-a", "password": "synthetic-password-123"})).status_code == 403
            wrong_origin = await client.post("/api/auth/register", headers={"Origin": "https://example.invalid"}, json={"username": "synthetic-a", "password": "synthetic-password-123"})
            assert wrong_origin.status_code == 403
            wrong_runtime = await client.post("/api/auth/register", headers={"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": "wrong"}, json={"username": "synthetic-a", "password": "synthetic-password-123"})
            assert wrong_runtime.status_code == 409


@pytest.mark.asyncio
async def test_login_failures_are_generic_and_rate_limited(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime"))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            responses = [await client.post("/api/auth/login", headers=base, json={"username": "unknown-user", "password": "wrong"}) for _ in range(5)]
            assert all(response.status_code == 401 for response in responses)
            assert len({response.text for response in responses}) == 1
            throttled = await client.post("/api/auth/login", headers=base, json={"username": "unknown-user", "password": "wrong"})
            assert throttled.status_code == 429
            assert "unknown-user" not in throttled.text


def test_idle_expiry_revokes_server_side_session(tmp_path):
    repository = AuthRepository(tmp_path / "auth.sqlite3", idle_seconds=60, absolute_seconds=300)
    repository.initialize()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    repository.create_account("synthetic-owner", "synthetic-user", "synthetic-user", "$argon2id$synthetic",)
    token, _csrf = repository.create_session("synthetic-owner", now=now)
    assert repository.validate_session(token, now=now + timedelta(seconds=30)) is not None
    assert repository.validate_session(token, now=now + timedelta(seconds=91)) is None
    assert repository.validate_session(token, now=now + timedelta(seconds=31)) is None


def test_server_session_survives_repository_restart_and_revokes_afterward(tmp_path):
    path = tmp_path / "auth.sqlite3"
    first = AuthRepository(path)
    first.initialize()
    first.create_account("synthetic-owner", "synthetic-user", "synthetic-user", "$argon2id$synthetic")
    token, csrf = first.create_session("synthetic-owner")
    reopened = AuthRepository(path)
    reopened.initialize()
    principal = reopened.validate_session(token)
    assert principal is not None and principal.user_id == "synthetic-owner" and principal.csrf_token == csrf
    reopened.revoke(token)
    assert first.validate_session(token) is None


@pytest.mark.asyncio
async def test_two_synthetic_accounts_cannot_read_each_others_conversations(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime"))
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            for client, username in zip(clients, ("synthetic-a", "synthetic-b"), strict=True):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                response = await client.post("/api/auth/register", headers=base,
                                             json={"username": username, "password": "synthetic-password-123"})
                assert response.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": response.json()["csrf_token"]})
            tree = {"id": "synthetic-conversation", "title": "Synthetic record", "nodes": {}, "rootMessageIds": [], "selectedRootId": None}
            payload = {"assistant": "general", "conversation": tree, "preferences": {}, "selected_document_ids": []}
            saved = await clients[0].put("/api/conversations/general/synthetic-conversation", headers=headers[0], json=payload)
            assert saved.status_code == 200
            foreign = await clients[1].get("/api/conversations/general/synthetic-conversation", headers=headers[1])
            own_list = await clients[1].get("/api/conversations?assistant=general", headers=headers[1])
            assert foreign.status_code == 404
            assert own_list.json()["total"] == 0
        finally:
            await clients[0].aclose()
            await clients[1].aclose()


@pytest.mark.asyncio
async def test_conversation_cannot_store_another_owners_document_selection(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "runtime"))
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            for client, username in zip(clients, ("synthetic-a", "synthetic-b"), strict=True):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                response = await client.post("/api/auth/register", headers=base,
                                             json={"username": username, "password": "synthetic-password-123"})
                headers.append({**base, "X-DocuMind-CSRF": response.json()["csrf_token"]})
            owner_a = clients[0].cookies.get("documind_session")
            assert owner_a is not None
            principal_a = app.state.auth_repository.validate_session(owner_a)
            document = app.state.document_repository.create_document({
                "id": "synthetic-doc-a", "owner_id": principal_a.user_id, "original_filename": "synthetic.txt",
                "file_type": "txt", "file_size": 10, "sha256": "a" * 64,
                "storage_key": principal_a.user_id + "/synthetic.txt", "file_metadata": {}, "job_id": "synthetic-job-a",
            })
            assert document.id == "synthetic-doc-a"
            tree = {"id": "synthetic-document-conversation", "title": "Synthetic", "nodes": {}, "rootMessageIds": [], "selectedRootId": None}
            payload = {"assistant": "document", "conversation": tree, "selected_document_ids": [document.id]}
            rejected = await clients[1].put("/api/conversations/document/synthetic-document-conversation", headers=headers[1], json=payload)
            assert rejected.status_code == 422
            assert (await clients[1].get("/api/conversations?assistant=document", headers=headers[1])).json()["total"] == 0
        finally:
            await clients[0].aclose()
            await clients[1].aclose()
