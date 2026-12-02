from __future__ import annotations

import asyncio
import os

import pytest

from jersey.services.process import ProcessExecutionError, run_json_process


@pytest.mark.asyncio
async def test_json_process_round_trip() -> None:
    result = await run_json_process(
        "tests.fake_parser",
        "echo",
        {"value": "Jersey"},
        timeout_seconds=5,
        env=os.environ.copy(),
    )
    assert result == {"echo": {"value": "Jersey"}}


@pytest.mark.asyncio
async def test_nonzero_exit_code_is_reported() -> None:
    with pytest.raises(ProcessExecutionError, match="exited with code 9"):
        await run_json_process(
            "tests.fake_parser",
            "fail",
            {},
            timeout_seconds=5,
            env=os.environ.copy(),
        )


@pytest.mark.asyncio
async def test_invalid_json_is_reported() -> None:
    with pytest.raises(ProcessExecutionError, match="invalid JSON"):
        await run_json_process(
            "tests.fake_parser",
            "invalid",
            {},
            timeout_seconds=5,
            env=os.environ.copy(),
        )


@pytest.mark.asyncio
async def test_timeout_terminates_child_process() -> None:
    with pytest.raises(ProcessExecutionError, match="timed out"):
        await run_json_process(
            "tests.fake_parser",
            "sleep",
            {},
            timeout_seconds=0.1,
            env=os.environ.copy(),
        )


@pytest.mark.asyncio
async def test_task_cancellation_terminates_child_process() -> None:
    task = asyncio.create_task(
        run_json_process(
            "tests.fake_parser",
            "sleep",
            {},
            timeout_seconds=10,
            env=os.environ.copy(),
        )
    )
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
