"""SSE response that closes its execution iterator when the client disconnects."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send


class CancellableStreamingResponse(StreamingResponse):
    def __init__(self, content: AsyncIterator[bytes], cancellation: Any, **kwargs: Any) -> None:
        super().__init__(content, **kwargs)
        self.cancellation = cancellation

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        disconnected = False
        cancel_class = anyio.get_cancelled_exc_class()

        async with anyio.create_task_group() as task_group:
            async def watch_disconnect() -> None:
                nonlocal disconnected
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        disconnected = True
                        self.cancellation.set()
                        task_group.cancel_scope.cancel()
                        return

            task_group.start_soon(watch_disconnect)
            try:
                await self.stream_response(send)
            except OSError:
                disconnected = True
                self.cancellation.set()
            except cancel_class:
                if not disconnected:
                    raise
                self.cancellation.set()
            finally:
                task_group.cancel_scope.cancel()
                close = getattr(self.body_iterator, "aclose", None)
                if close is not None:
                    with anyio.CancelScope(shield=True):
                        await close()

        if self.background is not None:
            await self.background()
