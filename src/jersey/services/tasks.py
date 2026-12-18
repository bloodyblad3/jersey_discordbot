from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any, ParamSpec, Protocol

P = ParamSpec("P")


def continue_loop_on_error(
    logger: logging.Logger,
    task_name: str,
) -> Callable[[Callable[P, Coroutine[Any, Any, None]]], Callable[P, Coroutine[Any, Any, None]]]:
    """Keep a periodic discord.py task alive after unexpected iteration failures.

    Cancellation is deliberately propagated so cog unload and graceful shutdown
    can stop the loop without being mistaken for a recoverable application error.
    """

    def decorator(
        callback: Callable[P, Coroutine[Any, Any, None]],
    ) -> Callable[P, Coroutine[Any, Any, None]]:
        @wraps(callback)
        async def guarded(*args: P.args, **kwargs: P.kwargs) -> None:
            try:
                await callback(*args, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "%s failed; the next scheduled iteration will retry",
                    task_name,
                )

        return guarded

    return decorator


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
