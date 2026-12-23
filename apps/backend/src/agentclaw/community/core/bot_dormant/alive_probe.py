"""Bounded sliding-window concurrency helper for dormant Bot /alive probes.

Only the async ``check_alive`` network probes run concurrently (at most
``concurrency`` tasks in flight at any instant). Decision callbacks execute
serially on the event-loop thread so callers can safely use a single
SQLAlchemy ``Session`` without cross-coroutine sharing.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from agentclaw.community.core.bot_dormant.baas_client import AliveResult
from agentclaw.community.core.bot_dormant.candidates import Candidate
from agentclaw.community.core.bot_dormant.scan_lock import ScanLeaseLostError


async def probe_candidates_bounded(
    candidates: Sequence[Candidate],
    *,
    concurrency: int,
    probe: Callable[[Candidate], Awaitable[AliveResult]],
    on_result: Callable[[Candidate, AliveResult], None],
    on_error: Callable[[Candidate, Exception], None],
    assert_lease: Callable[[], None],
) -> None:
    """Probe candidates with a bounded sliding window and serial decision callbacks.

    Guarantees:
    - Never creates more than ``max(1, concurrency)`` in-flight tasks at once.
    - Completes fast probes without head-of-line blocking behind slow ones.
    - Calls ``assert_lease()`` before dispatching each probe and before
      invoking each decision/error callback.
    - On ``ScanLeaseLostError``, ``asyncio.CancelledError``, or any other
      non-``Exception`` ``BaseException``, immediately cancels and drains all
      remaining in-flight tasks before re-raising so no unretrieved-exception
      warnings leak.
    """
    if not candidates:
        return

    window_size = max(1, concurrency)
    pending_iter = iter(candidates)
    in_flight: dict[asyncio.Task[AliveResult], Candidate] = {}

    def _fill_window() -> None:
        while len(in_flight) < window_size:
            try:
                candidate = next(pending_iter)
            except StopIteration:
                break
            assert_lease()
            task: asyncio.Task[AliveResult] = asyncio.create_task(probe(candidate))
            in_flight[task] = candidate

    try:
        _fill_window()
        while in_flight:
            done, _ = await asyncio.wait(
                in_flight.keys(),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                candidate = in_flight.pop(task)
                if task.cancelled():
                    raise asyncio.CancelledError
                exc = task.exception()
                assert_lease()
                if exc is not None:
                    if isinstance(exc, ScanLeaseLostError) or not isinstance(
                        exc, Exception
                    ):
                        raise exc
                    on_error(candidate, exc)
                else:
                    on_result(candidate, task.result())
            _fill_window()
    finally:
        if in_flight:
            remaining = list(in_flight.keys())
            in_flight.clear()
            for task in remaining:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*remaining, return_exceptions=True)
