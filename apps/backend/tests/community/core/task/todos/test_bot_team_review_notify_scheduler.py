from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.bot_team_review_notify_scheduler import (
    TodoBotTeamReviewNotifyScheduler,
)
from agentclaw.community.di.todo_config import TodoBotTeamReviewNotifySchedulerConfig
from agentclaw.community.plugin_api.cache import CachePlugin

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


class _Notifications:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute_once(self, *, now: datetime, batch_size: int) -> dict[str, int | list[str]]:
        self.calls.append({"now": now, "batch_size": batch_size})
        return {
            "inspected": 1,
            "candidates": 1,
            "sent": 1,
            "skipped": 0,
            "failed": 0,
            "failures": [],
        }


class _Cache(CachePlugin):
    def __init__(self, token: str | None = "lease") -> None:
        self.token = token
        self.acquired: list[tuple[str, int]] = []
        self.released: list[tuple[str, str]] = []

    def acquire_lock_strict(self, key: str, ttl: int) -> str | None:
        self.acquired.append((key, ttl))
        return self.token

    def release_lock(self, key: str, token: str) -> bool:
        self.released.append((key, token))
        return True


def test_review_notify_scheduler_runs_under_the_distributed_lease() -> None:
    notifications = _Notifications()
    cache = _Cache()
    scheduler = TodoBotTeamReviewNotifyScheduler(
        notifications,
        cache,
        TodoBotTeamReviewNotifySchedulerConfig(
            enabled=True,
            interval=2,
            interval_jitter=0,
            batch_size=20,
            lock_ttl=420,
        ),
    )

    result = asyncio.run(scheduler.run_once())

    assert result == {
        "status": "executed",
        "inspected": 1,
        "candidates": 1,
        "sent": 1,
        "skipped": 0,
        "failed": 0,
        "failures": [],
    }
    assert notifications.calls[0]["batch_size"] == 20
    assert cache.acquired == [("todo:bot-team-review-notify", 420)]
    assert cache.released == [("todo:bot-team-review-notify", "lease")]


def test_review_notify_scheduler_skips_work_when_lock_held() -> None:
    notifications = _Notifications()
    scheduler = TodoBotTeamReviewNotifyScheduler(
        notifications,
        _Cache(token=None),
        TodoBotTeamReviewNotifySchedulerConfig(enabled=True, batch_size=20),
    )

    assert asyncio.run(scheduler.run_once()) == {"status": "lock_held"}
    assert notifications.calls == []


async def _start_and_stop_disabled_scheduler() -> None:
    notifications = _Notifications()
    scheduler = TodoBotTeamReviewNotifyScheduler(
        notifications,
        _Cache(token=None),
        TodoBotTeamReviewNotifySchedulerConfig(enabled=False),
    )
    await scheduler.startup()
    assert notifications.calls == []
    assert scheduler._loop_task is None
    await scheduler.shutdown()


def test_review_notify_scheduler_does_not_start_when_disabled() -> None:
    asyncio.run(_start_and_stop_disabled_scheduler())
