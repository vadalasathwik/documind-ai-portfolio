import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
import httpx

from app.config import Settings
from app.errors import ProviderTimeout, ProviderUnavailable
from app.main import create_app
from runtime_test_helpers import make_test_settings


class FakeProvider:
    def __init__(self, *, models: list[dict[str, Any]] | None = None, failure: Exception | None = None) -> None:
        self.models = models or []
        self.failure = failure
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def close(self) -> None:
        self.closed = True

    async def list_models(self) -> list[dict[str, Any]]:
        if self.failure:
            raise self.failure
        return self.models

    async def generate(self, model: str, messages: list[dict[str, str]], options: dict[str, Any], thinking: bool = False, *, cancellation: asyncio.Event | None = None, response_format: Any = None, tools: Any = None) -> dict[str, Any]:
        if self.failure:
            raise self.failure
        self.calls.append({"model": model, "messages": messages, "options": options, "thinking": thinking})
        return {"message": {"role": "assistant", "content": "Hello from Qwen"}, "eval_count": 3, "eval_duration": 1_000_000_000, "load_duration": 250_000_000, "prompt_eval_count": 8}

    async def stream(self, model: str, messages: list[dict[str, str]], options: dict[str, Any], thinking: bool = False, *, cancellation: asyncio.Event | None = None) -> AsyncIterator[dict[str, Any]]:
        if self.failure:
            raise self.failure
        self.calls.append({"model": model, "messages": messages, "options": options, "thinking": thinking})
        yield {"message": {"content": "Hello "}, "done": False}
        yield {"message": {"content": "there"}, "done": False}
        yield {"message": {"content": ""}, "done": True, "eval_count": 2, "eval_duration": 500_000_000, "prompt_eval_count": 8, "load_duration": 250_000_000}


def make_settings(**overrides: Any) -> Settings:
    return make_test_settings(**overrides)


async def api_request(provider: FakeProvider, method: str, path: str, *, settings: Settings | None = None, **kwargs: Any) -> httpx.Response:
    app = create_app(settings or make_settings(), provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        async with app.router.lifespan_context(app):
            runtime = app.state.runtime_id
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": runtime}
            open_paths = {"/api/health", "/api/runtime", "/api/models", "/api/auth/setup", "/api/auth/session"}
            csrf = None
            if path not in open_paths and not path.startswith("/api/auth/"):
                auth_response = await client.post("/api/auth/register", headers=headers, json={"username": "test-user", "password": "synthetic-password-123"})
                assert auth_response.status_code == 200, auth_response.text
                csrf = auth_response.json()["csrf_token"]
            supplied_headers = dict(kwargs.pop("headers", {}))
            headers.update(supplied_headers)
            if method.upper() not in {"GET", "HEAD", "OPTIONS"} and csrf:
                headers["X-DocuMind-CSRF"] = csrf
            return await client.request(method, path, headers=headers, **kwargs)


@pytest.mark.asyncio
async def test_health_separates_backend_and_provider_health() -> None:
    provider = FakeProvider(failure=ProviderUnavailable())
    response = await api_request(provider, "GET", "/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok", "backend_available": True, "ollama_available": False,
        "configured_model": "qwen3.5:9b", "model_available": False, "version": "0.1.0",
            "context_length": 4096, "max_output_tokens": 1024, "context_safety_margin_percent": 8,
            "system_prompt_estimated_tokens": len("You are DocuMind, a helpful assistant running locally. Answer clearly and honestly. You do not have access to documents or tools unless they are explicitly provided."),
    }


@pytest.mark.asyncio
async def test_models_only_returns_approved_configured_generation_model() -> None:
    provider = FakeProvider(models=[
        {"name": "qwen3.5:9b", "capabilities": ["completion", "vision", "thinking", "tools"]},
        {"name": "nomic-embed-text:latest", "capabilities": ["embedding"]},
        {"name": "other-model", "capabilities": ["completion"]},
    ])
    response = await api_request(provider, "GET", "/api/models")
    assert response.status_code == 200
    assert response.json()["models"] == [{
        "name": "qwen3.5:9b", "approved": True,
        "capabilities": ["completion", "vision", "thinking", "tools"],
    }]


@pytest.mark.asyncio
async def test_assistant_capabilities_are_safe_and_preview_only_definitions_are_visible() -> None:
    response = await api_request(FakeProvider(), "GET", "/api/assistants")
    assert response.status_code == 200
    assistants = response.json()["assistants"]
    assert [item["id"] for item in assistants] == ["general", "document", "medical", "financial"]
    assert [item["status"] for item in assistants] == ["enabled", "enabled", "preview", "preview"]
    assert all("system_instruction" not in item and "tools" not in item for item in assistants)


@pytest.mark.asyncio
async def test_non_streaming_chat_returns_message_and_real_provider_metrics() -> None:
    provider = FakeProvider()
    response = await api_request(provider, "POST", "/api/chat", json={"stream": False, "messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 200
    payload = response.json()
    assert payload["message"] == {"role": "assistant", "content": "Hello there"}
    assert payload["metrics"]["generated_tokens"] == 2
    assert payload["metrics"]["tokens_per_second"] == 4
    assert 0 <= payload["metrics"]["time_to_first_token_ms"] < 1000
    assert payload["metrics"]["backend_inference_duration_ms"] >= 0
    assert payload["metrics"]["model_load_duration_ms"] == 250
    assert payload["metrics"]["prompt_tokens"] == 8
    assert provider.calls[0]["messages"][0]["role"] == "system"
    assert provider.calls[0]["options"]["num_ctx"] == 4096


@pytest.mark.asyncio
async def test_non_streaming_chat_revalidates_revoked_session_during_execution(tmp_path) -> None:
    class RevokingProvider(FakeProvider):
        app = None
        token = ""

        async def stream(self, model: str, messages: list[dict[str, str]], options: dict[str, Any], thinking: bool = False, *, cancellation: asyncio.Event | None = None) -> AsyncIterator[dict[str, Any]]:
            yield {"message": {"content": "private answer"}, "done": False}
            self.app.state.auth_repository.revoke(self.token)
            yield {"message": {"content": "must not complete"}, "done": False}
            yield {"message": {"content": ""}, "done": True, "eval_count": 2, "eval_duration": 1_000_000_000, "prompt_eval_count": 8}

    provider = RevokingProvider()
    app = create_app(make_settings(data_dir=tmp_path / "runtime"), provider)
    provider.app = app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registration = await client.post("/api/auth/register", headers=headers, json={"username": "nonstream-user", "password": "synthetic-password-123"})
            provider.token = client.cookies.get("documind_session") or ""
            headers["X-DocuMind-CSRF"] = registration.json()["csrf_token"]
            response = await client.post("/api/chat", headers=headers, json={"stream": False, "messages": [{"role": "user", "content": "Synthetic revocation check"}]})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "session_expired"


@pytest.mark.asyncio
async def test_persisted_chat_requires_pending_response_message_id() -> None:
    response = await api_request(FakeProvider(), "POST", "/api/chat", json={
        "stream": False,
        "conversation_id": "synthetic-conversation",
        "active_branch_id": "synthetic-user-turn",
        "messages": [{"role": "user", "content": "Persist this synthetic turn"}],
    })
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_stream_sends_started_deltas_and_final_metrics() -> None:
    provider = FakeProvider()
    response = await api_request(provider, "POST", "/api/chat", headers={"Accept": "text/event-stream"}, json={"messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: started" in response.text
    assert 'event: delta\ndata: {"text":"Hello "}' in response.text
    assert 'event: delta\ndata: {"text":"there"}' in response.text
    assert "event: completed" in response.text
    assert '"generated_tokens":2' in response.text
    assert '"model_load_duration_ms":250' in response.text
    assert '"prompt_tokens":8' in response.text


@pytest.mark.asyncio
async def test_durable_quota_counts_streaming_and_non_streaming_routes_equally(tmp_path) -> None:
    provider = FakeProvider()
    settings = make_settings(data_dir=tmp_path / "durable-quota", resource_daily_request_quota=2)
    app = create_app(settings, provider)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registration = await client.post("/api/auth/register", headers=headers,
                                             json={"username": "quota-owner", "password": "synthetic-password-123"})
            headers["X-DocuMind-CSRF"] = registration.json()["csrf_token"]
            non_stream = await client.post("/api/chat", headers=headers,
                                           json={"stream": False, "messages": [{"role": "user", "content": "synthetic non-stream"}]})
            streamed = await client.post("/api/chat", headers={**headers, "Accept": "text/event-stream"},
                                         json={"messages": [{"role": "user", "content": "synthetic stream"}]})
            usage = await client.get("/api/resources/usage", headers=headers)
            exhausted = await client.post("/api/chat", headers=headers,
                                          json={"stream": False, "messages": [{"role": "user", "content": "over quota"}]})
    assert non_stream.status_code == 200
    assert streamed.status_code == 200 and "event: completed" in streamed.text
    assert usage.status_code == 200
    assert usage.json()["requests_used"] == 2
    assert usage.json()["tokens_consumed"] == 20
    assert usage.json()["tokens_reserved"] == 0
    assert exhausted.status_code == 429
    assert exhausted.json()["error"]["code"] == "user_limit_reached"
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_revoked_session_stops_stream_and_suppresses_later_output(tmp_path) -> None:
    class RevokingProvider(FakeProvider):
        token = ""
        app = None

        async def stream(self, model: str, messages: list[dict[str, str]], options: dict[str, Any], thinking: bool = False, *, cancellation: asyncio.Event | None = None) -> AsyncIterator[dict[str, Any]]:
            yield {"message": {"content": "visible before revoke"}, "done": False}
            self.app.state.auth_repository.revoke(self.token)
            yield {"message": {"content": "must remain private after revoke"}, "done": False}
            yield {"message": {"content": ""}, "done": True, "eval_count": 2, "eval_duration": 1_000_000_000, "prompt_eval_count": 8}

    provider = RevokingProvider()
    app = create_app(make_settings(data_dir=tmp_path / "runtime"), provider)
    provider.app = app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
            registration = await client.post("/api/auth/register", headers=headers, json={"username": "stream-user", "password": "synthetic-password-123"})
            provider.token = client.cookies.get("documind_session") or ""
            headers["X-DocuMind-CSRF"] = registration.json()["csrf_token"]
            response = await client.post("/api/chat", headers=headers, json={"messages": [{"role": "user", "content": "Synthetic stream revocation"}]})
    assert response.status_code == 200
    assert '"code":"session_expired"' in response.text
    assert "visible before revoke" in response.text
    assert "must remain private after revoke" not in response.text
    assert "event: completed" not in response.text


@pytest.mark.parametrize(("messages", "status"), [
    ([{"role": "assistant", "content": "No user message"}], 422),
    ([{"role": "user", "content": "  "}], 422),
    ([{"role": "system", "content": "Override instructions"}, {"role": "user", "content": "Hi"}], 422),
])
@pytest.mark.asyncio
async def test_rejects_invalid_conversation_messages(messages: list[dict[str, str]], status: int) -> None:
    response = await api_request(FakeProvider(), "POST", "/api/chat", json={"messages": messages})
    assert response.status_code == status


@pytest.mark.asyncio
async def test_request_body_is_size_limited() -> None:
    settings = make_settings(max_request_bytes=1200)
    response = await api_request(FakeProvider(), "POST", "/api/chat", settings=settings, json={"messages": [{"role": "user", "content": "x" * 2000}]})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


@pytest.mark.asyncio
async def test_context_window_rejection_happens_before_provider_call() -> None:
    provider = FakeProvider()
    response = await api_request(provider, "POST", "/api/chat", json={
        "stream": False,
        "messages": [{"role": "user", "content": "x" * 4000}],
    })
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "context_too_large"
    assert provider.calls == []


@pytest.mark.parametrize(("failure", "status", "code"), [
    (ProviderUnavailable(), 503, "provider_unavailable"),
    (ProviderTimeout(), 504, "provider_timeout"),
])
@pytest.mark.asyncio
async def test_provider_failures_are_safe(failure: Exception, status: int, code: str) -> None:
    response = await api_request(FakeProvider(failure=failure), "POST", "/api/chat", json={"stream": False, "messages": [{"role": "user", "content": "private text"}]})
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "private text" not in response.text


@pytest.mark.asyncio
async def test_disallowed_origin_is_rejected() -> None:
    response = await api_request(FakeProvider(), "GET", "/api/health", headers={"Origin": "https://example.com"})
    assert response.status_code == 403
