from __future__ import annotations

import asyncio

import pytest

from jersey.services.keyed_lock import KeyedLockPool


@pytest.mark.asyncio
async def test_keyed_lock_serializes_same_key_and_releases_idle_entries() -> None:
    pool = KeyedLockPool[str]()
    events: list[str] = []

    async def worker(name: str) -> None:
        async with pool.hold("same"):
            events.append(f"start:{name}")
            await asyncio.sleep(0)
            events.append(f"end:{name}")

    await asyncio.gather(worker("first"), worker("second"))

    assert events in (
        ["start:first", "end:first", "start:second", "end:second"],
        ["start:second", "end:second", "start:first", "end:first"],
    )
    assert pool.active_key_count == 0


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_leak_keyed_lock_entry() -> None:
    pool = KeyedLockPool[int]()
    async with pool.hold(7):
        waiter_started = asyncio.Event()
        waiter = asyncio.create_task(_wait_for_lock(pool, 7, waiter_started))
        await waiter_started.wait()
        assert pool.active_key_count == 1
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        assert pool.active_key_count == 1
    assert pool.active_key_count == 0


async def _wait_for_lock(
    pool: KeyedLockPool[int],
    key: int,
    started: asyncio.Event,
) -> None:
    started.set()
    async with pool.hold(key):
        pass


@pytest.mark.asyncio
async def test_different_keys_can_run_concurrently() -> None:
    pool = KeyedLockPool[str]()
    entered: set[str] = set()
    release = asyncio.Event()

    async def worker(key: str) -> None:
        async with pool.hold(key):
            entered.add(key)
            if len(entered) == 2:
                release.set()
            await release.wait()

    await asyncio.wait_for(asyncio.gather(worker("a"), worker("b")), timeout=1)
    assert entered == {"a", "b"}
    assert pool.active_key_count == 0
