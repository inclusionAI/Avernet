from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.progress_projection_scheduler import (
    TodoProgressProjectionScheduler,
)
from agentclaw.community.di.todo_config import TodoProgressProjectionConfig


class _Projection:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute_once(
        self, *, now: datetime, batch_size: int, message_limit: int
    ) -> tuple[dict[str, int], tuple[str, ...]]:
        self.calls.append(
            {"now": now, "batch_size": batch_size, "message_limit": message_limit}
        )
        return {"inspected": 1, "updated": 1, "failed": 0}, ()


class _Cache:
    def __init__(self, token: str | None = "lease") -> None:
        self.token = token
        self.released: list[tuple[str, str]] = []

    def acquire_lock_strict(self, key: str, ttl: int) -> str | None:
        assert key == "todo:progress-projection"
        assert ttl == 120
        return self.token

    def release_lock(self, key: str, token: str) -> bool:
        self.released.append((key, token))
        return True


def _config() -> TodoProgressProjectionConfig:
    return TodoProgressProjectionConfig(
        enabled=True,
        interval=300,
        interval_jitter=0,
        batch_size=10,
        lock_ttl=120,
        message_limit=100,
    )


def test_scheduler_runs_projection_once_under_the_distributed_lease() -> None:
    import asyncio

    projection = _Projection()
    cache = _Cache()
    scheduler = TodoProgressProjectionScheduler(projection, cache, _config())

    result = asyncio.run(scheduler.run_once())

    assert result == {
        "status": "executed",
        "inspected": 1,
        "updated": 1,
        "failed": 0,
        "failed_todos": [],
    }
    assert len(projection.calls) == 1
    assert projection.calls[0]["batch_size"] == 10
    assert projection.calls[0]["message_limit"] == 100
    assert projection.calls[0]["now"].tzinfo is not None
    assert cache.released


def test_scheduler_skips_when_another_process_holds_the_lease() -> None:
    import asyncio

    projection = _Projection()
    scheduler = TodoProgressProjectionScheduler(
        projection, _Cache(token=None), _config()
    )

    assert asyncio.run(scheduler.run_once()) == {"status": "lock_held"}
    assert projection.calls == []
