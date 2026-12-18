import httpx
import pytest

from app.errors import InvalidProviderResponse, ModelUnavailable
from app.ollama import OllamaProvider


@pytest.mark.asyncio
async def test_provider_decodes_realistic_chunked_stream_lines() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        body = request.read()
        assert b'"num_ctx":4096' in body
        return httpx.Response(200, content=(
            b'{"message":{"content":"Hi "},"done":false}\n'
            b'{"message":{"content":"there"},"done":false}\n'
            b'{"message":{"content":""},"done":true}\n'
        ), headers={"content-type": "application/x-ndjson"})

    provider = OllamaProvider("http://127.0.0.1:11434", 3)
    await provider.close()
    provider._client = httpx.AsyncClient(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    chunks: list[dict[str, object]] = []
    async for chunk in provider.stream("qwen3.5:9b", [{"role": "user", "content": "Hi"}], {"num_ctx": 4096}):
        chunks.append(chunk)
    await provider.close()
    assert [item["message"]["content"] for item in chunks] == ["Hi ", "there", ""]  # type: ignore[index]


@pytest.mark.asyncio
async def test_provider_rejects_malformed_stream_json() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{not json}\n")

    provider = OllamaProvider("http://127.0.0.1:11434", 3)
    await provider.close()
    provider._client = httpx.AsyncClient(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(InvalidProviderResponse):
            async for _ in provider.stream("qwen3.5:9b", [], {}):
                pass
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_provider_maps_missing_model_during_stream() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    provider = OllamaProvider("http://127.0.0.1:11434", 3)
    await provider.close()
    provider._client = httpx.AsyncClient(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ModelUnavailable):
            async for _ in provider.stream("qwen3.5:9b", [], {}):
                pass
    finally:
        await provider.close()
