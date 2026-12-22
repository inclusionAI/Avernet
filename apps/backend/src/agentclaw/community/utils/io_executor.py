"""Named bounded I/O thread pools for offloading blocking calls off the event loop.

Provides physically separated pools so slow HTTP transport calls (``transport``)
cannot starve Cron preparation / DB / control-plane reads (``cron``), and neither
competes with asyncio's small default ``to_thread`` executor.

Every submitted callable runs inside ``contextvars.copy_context().run(...)`` so
tenant, timing timeline, and runtime-binding ContextVars remain intact in worker
threads.
"""
from __future__ import annotations

import asyncio
import atexit
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import contextvars
import functools
import threading
from typing import Literal, ParamSpec, TypeVar

from agentclaw.community.log import get_logger

IoPoolName = Literal["cron", "transport"]

P = ParamSpec("P")
T = TypeVar("T")

# Physically isolated bounded pools; tasks in one pool must never synchronously
# wait on tasks submitted to the same pool.
_POOL_SPECS: dict[str, tuple[int, str]] = {
    "cron": (8, "cron-io"),
    "transport": (8, "adapter-io"),
}


class _NamedIoExecutorPool:
    """Lock-guarded lazy registry of named bounded ``ThreadPoolExecutor``s."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._executors: dict[str, ThreadPoolExecutor] = {}

    def get_executor(self, pool_name: str) -> ThreadPoolExecutor:
        spec = _POOL_SPECS.get(pool_name)
        if spec is None:
            raise ValueError(f"Unknown I/O executor pool: {pool_name!r}")
        max_workers, prefix = spec
        with self._lock:
            executor = self._executors.get(pool_name)
            if executor is None:
                executor = ThreadPoolExecutor(
                    max_workers=max_workers,
                    thread_name_prefix=prefix,
                )
                self._executors[pool_name] = executor
                get_logger().info(
                    "io_executor.created pool=%s max_workers=%s", pool_name, max_workers
                )
            return executor

    def shutdown(self, *, wait: bool = False) -> None:
        with self._lock:
            executors = list(self._executors.values())
            self._executors.clear()
        for executor in executors:
            executor.shutdown(wait=wait, cancel_futures=False)


_EXECUTOR_POOL = _NamedIoExecutorPool()


def shutdown_io_executors(*, wait: bool = False) -> None:
    """Shut down all lazily created named I/O executors."""
    _EXECUTOR_POOL.shutdown(wait=wait)


atexit.register(shutdown_io_executors)


async def run_in_io_executor(
    pool_name: IoPoolName,
    fn: Callable[P, T],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    """Run blocking ``fn(*args, **kwargs)`` in the named bounded I/O pool."""
    executor = _EXECUTOR_POOL.get_executor(pool_name)
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    call = functools.partial(ctx.run, fn, *args, **kwargs)
    return await loop.run_in_executor(executor, call)
