"""Tests for named bounded I/O executors and timed_thread transport routing."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import threading
from time import perf_counter

import pytest

from agentclaw.community.utils import runtime_list_timing as timing
from agentclaw.community.utils.io_executor import (
    run_in_io_executor,
    shutdown_io_executors,
)

_TEST_TENANT: ContextVar[str] = ContextVar("test_io_executor_tenant", default="unset")


@pytest.mark.asyncio
async def test_named_pools_run_in_isolated_prefixed_threads_and_propagate_contextvars():
    token = _TEST_TENANT.set("tenant-alpha")
    try:
        cron_thread, cron_tenant = await run_in_io_executor(
            "cron", lambda: (threading.current_thread().name, _TEST_TENANT.get())
        )
        transport_thread, transport_tenant = await run_in_io_executor(
            "transport", lambda: (threading.current_thread().name, _TEST_TENANT.get())
        )
    finally:
        _TEST_TENANT.reset(token)

    assert cron_thread.startswith("cron-io")
    assert transport_thread.startswith("adapter-io")
    assert cron_thread != transport_thread
    assert cron_tenant == "tenant-alpha"
    assert transport_tenant == "tenant-alpha"


@pytest.mark.asyncio
async def test_unknown_pool_name_raises_value_error():
    with pytest.raises(ValueError, match="Unknown I/O executor pool"):
        await run_in_io_executor("unknown", lambda: None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_run_in_io_executor_propagates_exceptions_and_kwargs():
    def echo(prefix: str, *, suffix: str) -> str:
        return f"{prefix}:{suffix}"

    assert await run_in_io_executor("cron", echo, "a", suffix="b") == "a:b"

    def boom() -> None:
        raise RuntimeError("io failed")

    with pytest.raises(RuntimeError, match="io failed"):
        await run_in_io_executor("transport", boom)


@pytest.mark.asyncio
async def test_timed_thread_routes_transport_to_adapter_pool_and_keeps_timeline_order():
    timeline = timing.Timeline(started=perf_counter())
    tl_token = timing.current.set(timeline)
    tenant_token = _TEST_TENANT.set("tenant-beta")
    try:
        t_name, t_tenant = await timing.timed_thread(
            "transport", lambda: (threading.current_thread().name, _TEST_TENANT.get())
        )
        other_name = await timing.timed_thread(
            "resolve", lambda: threading.current_thread().name
        )
    finally:
        _TEST_TENANT.reset(tenant_token)
        timing.current.reset(tl_token)

    assert t_name.startswith("adapter-io")
    assert t_tenant == "tenant-beta"
    assert not other_name.startswith("adapter-io")
    assert not other_name.startswith("cron-io")

    point_names = [p.split(":", 1)[0] for p in timeline.points]
    assert point_names == [
        "transport.submit",
        "transport.start",
        "transport.done",
        "transport.resume",
        "resolve.submit",
        "resolve.start",
        "resolve.done",
        "resolve.resume",
    ]


@pytest.mark.asyncio
async def test_timed_thread_without_timeline_still_routes_transport_pool():
    assert timing.current.get() is None
    t_name = await timing.timed_thread("transport", lambda: threading.current_thread().name)
    other_name = await timing.timed_thread("lookup", lambda: threading.current_thread().name)
    assert t_name.startswith("adapter-io")
    assert not other_name.startswith("adapter-io")


@pytest.mark.asyncio
async def test_shutdown_io_executors_allows_clean_recreation():
    first = await run_in_io_executor("cron", lambda: threading.current_thread().name)
    assert first.startswith("cron-io")
    shutdown_io_executors(wait=True)
    second = await run_in_io_executor("cron", lambda: threading.current_thread().name)
    assert second.startswith("cron-io")
    shutdown_io_executors(wait=True)


@pytest.mark.asyncio
async def test_cron_and_transport_pools_execute_concurrently_without_blocking():
    transport_entered = asyncio.Event()
    release_transport = threading.Event()
    loop = asyncio.get_running_loop()

    def slow_transport() -> str:
        loop.call_soon_threadsafe(transport_entered.set)
        assert release_transport.wait(2.0)
        return "transport-ok"

    transport_task = asyncio.create_task(run_in_io_executor("transport", slow_transport))
    try:
        await asyncio.wait_for(transport_entered.wait(), 2.0)
        cron_res = await asyncio.wait_for(
            run_in_io_executor("cron", lambda: "cron-ok"),
            2.0,
        )
        assert cron_res == "cron-ok"
        release_transport.set()
        assert await asyncio.wait_for(transport_task, 2.0) == "transport-ok"
    finally:
        release_transport.set()
        await asyncio.gather(transport_task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("pool", ["cron", "transport"])
async def test_ninth_task_waits_for_one_of_eight_workers(pool):
    loop = asyncio.get_running_loop()
    entered = asyncio.Queue()
    release = threading.Event()

    def block():
        loop.call_soon_threadsafe(entered.put_nowait, threading.get_ident())
        assert release.wait(10)

    workers = [asyncio.create_task(run_in_io_executor(pool, block)) for _ in range(8)]
    try:
        active = {await asyncio.wait_for(entered.get(), 2) for _ in workers}
        assert len(active) == 8
        ninth = asyncio.create_task(run_in_io_executor(pool, threading.get_ident))
        done, _ = await asyncio.wait([ninth], timeout=0.2)
        assert not done
    finally:
        release.set()
        await asyncio.gather(*workers)
    assert await asyncio.wait_for(ninth, 2) in active
