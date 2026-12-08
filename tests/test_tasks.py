from __future__ import annotations

import asyncio

import pytest

from jersey.services.tasks import cancel_loop


class FakeLoop:
    def __init__(self, task: asyncio.Task[None]) -> None:
        self.task = task
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        self.task.cancel()

    def get_task(self) -> asyncio.Task[None]:
        return self.task


@pytest.mark.asyncio
async def test_cancel_loop_waits_for_task_cleanup() -> None:
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def worker() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    task = asyncio.create_task(worker())
    await started.wait()
    loop = FakeLoop(task)

    await cancel_loop(loop)

    assert loop.cancelled
    assert task.cancelled()
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_cancel_loop_handles_a_loop_that_never_started() -> None:
    class EmptyLoop:
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

        def get_task(self) -> None:
            return None

    loop = EmptyLoop()
    await cancel_loop(loop)
    assert loop.cancelled
