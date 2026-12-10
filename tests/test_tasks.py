from __future__ import annotations

import asyncio
import logging

import pytest

from jersey.services.tasks import cancel_loop, continue_loop_on_error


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



@pytest.mark.asyncio
async def test_continue_loop_on_error_logs_failure_and_allows_next_iteration(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("jersey.tests.background_tasks")
    attempts = 0

    async def worker() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary database outage")

    guarded_worker = continue_loop_on_error(logger, "Test worker")(worker)

    with caplog.at_level(logging.ERROR, logger=logger.name):
        await guarded_worker()

    assert attempts == 1
    assert "Test worker failed" in caplog.text
    assert "next scheduled iteration will retry" in caplog.text

    await guarded_worker()
    assert attempts == 2


@pytest.mark.asyncio
async def test_continue_loop_on_error_propagates_cancellation() -> None:
    async def worker() -> None:
        raise asyncio.CancelledError

    guarded_worker = continue_loop_on_error(
        logging.getLogger("jersey.tests.background_tasks"),
        "Cancelled worker",
    )(worker)

    with pytest.raises(asyncio.CancelledError):
        await guarded_worker()
