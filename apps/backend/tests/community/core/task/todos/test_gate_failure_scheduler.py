from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.gate_failure_scheduler import (
    TodoGateFailureScheduler,
)
from agentclaw.community.di.todo_config import TodoGateFailureSchedulerConfig
from agentclaw.community.plugin_api.cache import CachePlugin

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


class _Interactions:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def process_gate_failures(
        self, *, now: datetime, batch_size: int
    ) -> dict[str, int | tuple[str, ...]]:
        self.calls.append({"now": now, "batch_size": batch_size})
        if self.fail:
            raise RuntimeError("delivery backend unavailable")
        return {
            "inspected": 1,
            "claimed": 1,
            "succeeded": 1,
            "failed": 0,
            "failed_interactions": (),
        }


class _Cache(CachePlugin):
    def __init__(self, token: str | None = "lease") -> None:
        self.token = token
        self.released: list[tuple[str, str]] = []

    def acquire_lock_strict(self, key: str, ttl: int) -> str | None:
        assert key == "todo:gate-failure-delivery"
        assert ttl == 360
        return self.token

    def release_lock(self, key: str, token: str) -> bool:
        self.released.append((key, token))
        return True


def test_gate_failure_scheduler_runs_under_the_distributed_lease() -> None:
    interactions = _Interactions()
    cache = _Cache()
    scheduler = TodoGateFailureScheduler(
        interactions,
        cache,
        TodoGateFailureSchedulerConfig(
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
        "succeeded": 1,
        "failed": 0,
        "failed_interactions": (),
    }
    assert interactions.calls[0]["batch_size"] == 5
    assert cache.released == [("todo:gate-failure-delivery", "lease")]


def test_gate_failure_scheduler_skips_work_when_lock_held() -> None:
    interactions = _Interactions()
    scheduler = TodoGateFailureScheduler(
        interactions,
        _Cache(token=None),
        TodoGateFailureSchedulerConfig(
            enabled=True,
            interval=2,
            interval_jitter=0,
            batch_size=5,
            lock_ttl=360,
        ),
    )

    assert asyncio.run(scheduler.run_once()) == {"status": "lock_held"}
    assert interactions.calls == []
