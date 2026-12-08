from __future__ import annotations

import asyncio
from typing import Any, Protocol


class BackgroundLoop(Protocol):
    """The cancellation surface shared by discord.ext.tasks.Loop instances."""

    def cancel(self) -> None: ...

    def get_task(self) -> asyncio.Task[Any] | None: ...


async def cancel_loop(loop: BackgroundLoop) -> None:
    """Cancel a background loop and wait for its coroutine to finish cleanup."""
    task = loop.get_task()
    if task is None or task is asyncio.current_task():
        loop.cancel()
        return
    loop.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
