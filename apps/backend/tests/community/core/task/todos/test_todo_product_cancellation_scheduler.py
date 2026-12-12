from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from agentclaw.community.core.task.todos.product_cancellation_scheduler import (
    TodoProductCancellationScheduler,
)
from agentclaw.community.di.todo_config import TodoProductCancellationSchedulerConfig
from agentclaw.community.plugin_api.cache import CachePlugin

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


class _Cancellations:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def process_due_stop_requests(
        self,
        *,
        now: datetime,
        batch_size: int,
        retry_after: timedelta,
    ) -> dict[str, int]:
        self.calls.append(
            {
                "now": now,
                "batch_size": batch_size,
                "retry_after": retry_after,
            }
        )
        if self.fail:
            raise RuntimeError("runtime unavailable")
        return {"inspected": 1, "claimed": 1, "stopped": 1, "retried": 0}


class _Cache(CachePlugin):
    def __init__(self, token: str | None = "lease") -> None:
        self.token = token
        self.released: list[tuple[str, str]] = []

    def acquire_lock_strict(self, key: str, ttl: int) -> str | None:
        assert key == "todo:product-cancellation"
        assert ttl == 360
        return self.token

    def release_lock(self, key: str, token: str) -> bool:
        self.released.append((key, token))
        return True


def test_product_cancellation_scheduler_runs_under_the_distributed_lease() -> None:
    cancellations = _Cancellations()
    cache = _Cache()
    scheduler = TodoProductCancellationScheduler(
        cancellations,
        cache,
        TodoProductCancellationSchedulerConfig(
            enabled=True,
            interval=2,
            interval_jitter=0,
            batch_size=5,
            lock_ttl=360,
        ),
    )

    result = asyncio.run(scheduler.run_once())

    assert result == {
        "status": "executed",
        "inspected": 1,
        "claimed": 1,
        "stopped": 1,
        "retried": 0,
    }
    assert cancellations.calls[0]["batch_size"] == 5
    assert cancellations.calls[0]["retry_after"] == timedelta(seconds=2)
    assert cache.released == [("todo:product-cancellation", "lease")]


def test_product_cancellation_scheduler_skips_work_when_lock_held() -> None:
    cancellations = _Cancellations()
    scheduler = TodoProductCancellationScheduler(
        cancellations,
        _Cache(token=None),
        TodoProductCancellationSchedulerConfig(
            enabled=True,
            interval=2,
            interval_jitter=0,
            batch_size=5,
            lock_ttl=360,
        ),
    )

    assert asyncio.run(scheduler.run_once()) == {"status": "lock_held"}
    assert cancellations.calls == []


async def _start_and_stop_disabled_scheduler() -> None:
    cancellations = _Cancellations()
    scheduler = TodoProductCancellationScheduler(
        cancellations,
        _Cache(token=None),
        TodoProductCancellationSchedulerConfig(enabled=False),
    )
    await scheduler.startup()
    assert cancellations.calls == []
    assert scheduler._loop_task is None
    await scheduler.shutdown()


def test_product_cancellation_scheduler_does_not_start_when_disabled() -> None:
    asyncio.run(_start_and_stop_disabled_scheduler())
