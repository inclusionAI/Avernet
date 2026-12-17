"""Every run gets its own runtime and handler.

The worker used to hand every dispatch the same handler, and therefore the same
SubagentRuntime. One runtime's breaker, work queue and claim epoch then spanned
every run on the pod: a burst of timeouts inside one run tripped the breaker and
shed another run's agents, and the pod could only ever run one run's worth of
``max_width`` regardless of how many runs were waiting.

These tests pin the isolated shape without booting a runtime.

    python3 -m pytest tests/community/core/agentswarm/runtime/worker/test_run_isolation.py
"""

from __future__ import annotations

import pytest

from agentclaw.community.core.agentswarm.runtime.worker.impl import AgentSwarmWorker


class _FakeHandler:
    """Stands in for SwarmRunHandler: records which run it was driving."""

    def __init__(self, index: int) -> None:
        self.index = index
        self.seen: list[str] = []
        self.slice_lost: list[tuple[bool, str]] = []

    def set_slice_lost(self, lost: bool, run_id=None) -> None:  # noqa: D401
        self.slice_lost.append((lost, run_id))


def _worker_with_factory():
    """A worker whose factory mints a distinct handler each call."""
    made: list[_FakeHandler] = []

    def factory():
        h = _FakeHandler(len(made))
        made.append(h)
        return h

    worker = AgentSwarmWorker.__new__(AgentSwarmWorker)
    worker._handler = _FakeHandler(-1)          # the injected fallback
    worker._handler_factory = factory
    worker._run_handlers = {}
    return worker, made


def test_two_runs_get_different_handlers():
    worker, made = _worker_with_factory()

    a = worker._handler_for("run-a")
    b = worker._handler_for("run-b")

    assert a is not b, "runs must not share a handler/runtime"
    assert len(made) == 2


def test_same_run_reuses_its_handler():
    """A run keeps one runtime for its slice: re-creating would drop its queue."""
    worker, made = _worker_with_factory()

    first = worker._handler_for("run-a")
    again = worker._handler_for("run-a")

    assert first is again
    assert len(made) == 1, "a second handler for one run leaks a runtime"


def test_release_drops_only_that_run():
    worker, made = _worker_with_factory()
    worker._handler_for("run-a")
    worker._handler_for("run-b")

    worker._release_handler("run-a")

    assert "run-a" not in worker._run_handlers
    assert "run-b" in worker._run_handlers, "releasing one run must not drop another"


def test_without_factory_the_injected_handler_is_used():
    """Embedded uses and tests that inject one handler keep working."""
    worker = AgentSwarmWorker.__new__(AgentSwarmWorker)
    fallback = _FakeHandler(-1)
    worker._handler = fallback
    worker._handler_factory = None
    worker._run_handlers = {}

    assert worker._handler_for("run-a") is fallback
    assert worker._handler_for("run-b") is fallback


def test_handler_map_is_bounded_by_live_runs():
    """Handlers are dropped when a slice ends, so the map cannot grow forever."""
    worker, made = _worker_with_factory()

    for i in range(50):
        worker._handler_for(f"run-{i}")
        worker._release_handler(f"run-{i}")

    assert worker._run_handlers == {}, "finished runs must not accumulate handlers"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


class TestRunOnceConcurrency:
    """run_once overlaps dispatches instead of awaiting them in turn.

    Extracted shape: claim -> semaphore(worker_concurrency) -> create_task per
    dispatch -> gather(return_exceptions=True).
    """

    @staticmethod
    async def _shape(dispatches, concurrency, handler):
        import asyncio
        semaphore = asyncio.Semaphore(concurrency)

        async def _one(d):
            async with semaphore:
                await handler(d)

        tasks = [asyncio.create_task(_one(d)) for d in dispatches]
        if not tasks:
            return 0
        await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)

    def test_dispatches_overlap(self):
        import asyncio
        import time

        async def handler(_d):
            await asyncio.sleep(0.1)

        started = time.monotonic()
        n = asyncio.run(self._shape([{"run_id": "a"}, {"run_id": "b"}], 4, handler))
        elapsed = time.monotonic() - started

        assert n == 2
        assert elapsed < 0.18, f"dispatches serialised: {elapsed:.2f}s for 2x0.1s"

    def test_one_failing_dispatch_does_not_cancel_siblings(self):
        import asyncio

        done: list[str] = []

        async def handler(d):
            if d["run_id"] == "bad":
                raise RuntimeError("boom")
            await asyncio.sleep(0.01)
            done.append(d["run_id"])

        asyncio.run(self._shape(
            [{"run_id": "bad"}, {"run_id": "good"}], 4, handler))

        assert done == ["good"]

    def test_concurrency_cap_is_respected(self):
        import asyncio

        live = peak = 0

        async def handler(_d):
            nonlocal live, peak
            live += 1
            peak = max(peak, live)
            await asyncio.sleep(0.02)
            live -= 1

        asyncio.run(self._shape(
            [{"run_id": str(i)} for i in range(8)], 2, handler))

        assert peak <= 2, f"semaphore overrun: peak={peak}"


class TestPerRunPools:
    """Each run gets its own chat and platform thread pools.

    A shared pool let one run's chat legs — each holding a thread for up to
    bot_chat_timeout_seconds — occupy every thread and starve another run's bot
    creation. Pools are therefore per run, opened when the slice starts and
    closed when it ends.
    """

    def test_open_returns_distinct_pools_per_run(self):
        from agentclaw.community.plugins.community.agentswarm.chat.engine_ws import (
            close_run_bridges, open_run_bridges,
        )

        a = open_run_bridges("run-a", 4)
        b = open_run_bridges("run-b", 4)
        try:
            assert a is not b
            assert a.chat_executor() is not b.chat_executor()
            assert a.platform_executor() is not b.platform_executor()
        finally:
            close_run_bridges("run-a")
            close_run_bridges("run-b")

    def test_open_is_idempotent_for_one_run(self):
        from agentclaw.community.plugins.community.agentswarm.chat.engine_ws import (
            close_run_bridges, open_run_bridges,
        )

        first = open_run_bridges("run-a", 4)
        again = open_run_bridges("run-a", 4)
        try:
            assert first is again, "re-opening a live run must not leak a pool"
        finally:
            close_run_bridges("run-a")

    def test_close_forgets_the_run(self):
        from agentclaw.community.plugins.community.agentswarm.chat.engine_ws import (
            close_run_bridges, open_run_bridges, run_bridges,
        )

        open_run_bridges("run-a", 4)
        assert run_bridges("run-a") is not None
        close_run_bridges("run-a")
        assert run_bridges("run-a") is None

    def test_close_is_safe_twice(self):
        from agentclaw.community.plugins.community.agentswarm.chat.engine_ws import (
            close_run_bridges, open_run_bridges,
        )

        open_run_bridges("run-a", 4)
        close_run_bridges("run-a")
        close_run_bridges("run-a")   # must not raise

    def test_unknown_run_has_no_bridges(self):
        from agentclaw.community.plugins.community.agentswarm.chat.engine_ws import (
            run_bridges,
        )

        assert run_bridges("never-opened") is None
