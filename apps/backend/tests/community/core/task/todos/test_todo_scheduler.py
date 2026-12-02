from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import pytest

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import (
    EnsureProductColletResult,
    TodoProductColletStatus,
)
from agentclaw.community.core.task.todos.scheduler import TodoScheduler
from agentclaw.community.di.todo_config import TodoSchedulerConfig

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def _todo(
    todo_id: str,
    status: TodoStatus,
    *,
    product_collet_id: int | None = 11,
    owner_id: str = "owner_1",
    created_by: str = "creator_1",
) -> TodoRecord:
    return TodoRecord(
        todo_id=todo_id,
        space_id=7,
        title=todo_id,
        description="",
        bot_id="bot_1",
        bot_name="Bot One",
        status=status,
        collab_context_id=None,
        created_by=created_by,
        created_at=NOW,
        updated_at=NOW,
        owner_id=owner_id,
        product_collet_id=product_collet_id,
    )


def _config(
    *,
    enabled: bool = False,
    heartbeat: float = 10,
    interval: int = 60,
    batch_size: int = 50,
) -> TodoSchedulerConfig:
    return TodoSchedulerConfig(
        enabled=enabled,
        interval=interval,
        batch_size=batch_size,
        jitter=0,
        lock_ttl=30,
        heartbeat=heartbeat,  # type: ignore[arg-type]
    )


class _Repository:
    def __init__(
        self,
        rows: dict[TodoStatus, tuple[TodoRecord, ...]] | None = None,
    ) -> None:
        self.rows = rows or {status: () for status in TodoStatus}
        self.list_calls: list[tuple[TodoStatus, int]] = []
        self.transition_calls: list[dict[str, Any]] = []

    def list_todos_by_status(
        self, *, status: TodoStatus, limit: int,
        excluded_template_ids=(), excluded_todo_ids=(),
    ):
        self.list_calls.append((status, limit))
        return tuple(
            todo for todo in self.rows.get(status, ())
            if todo.template_id not in excluded_template_ids
            and todo.todo_id not in excluded_todo_ids
        )[:limit]

    def transition_status(self, **kwargs: Any) -> TodoRecord:
        self.transition_calls.append(kwargs)
        todo_id = str(kwargs["todo_id"])
        return replace(
            _todo(todo_id, TodoStatus.IN_PROGRESS),
            product_collet_id=11,
        )

    def get_todo(self, *, todo_id: str) -> TodoRecord:
        return _todo(todo_id, TodoStatus.IN_PROGRESS)


class _Creation:
    def __init__(
        self,
        *,
        status: TodoProductColletStatus = TodoProductColletStatus.READY,
        delay: float = 0,
        failures: set[str] | None = None,
    ) -> None:
        self.status = status
        self.delay = delay
        self.failures = failures or set()
        self.calls: list[dict[str, Any]] = []

    async def ensure_product_collet(self, **kwargs: Any) -> EnsureProductColletResult:
        if self.delay:
            await asyncio.sleep(self.delay)
        todo_id = str(kwargs["todo_id"])
        self.calls.append(kwargs)
        if todo_id in self.failures:
            raise RuntimeError(f"ensure {todo_id} failed")
        todo = _todo(todo_id, TodoStatus.NOT_STARTED)
        if self.status is TodoProductColletStatus.NOT_APPLICABLE:
            todo = replace(todo, product_collet_id=None)
        return EnsureProductColletResult(
            status=self.status,
            todo=todo,
            error_code=(
                None
                if self.status is TodoProductColletStatus.READY
                else self.status.value
            ),
        )

    async def start_product_todo(self, **kwargs: Any) -> TodoRecord:
        result = await self.ensure_product_collet(**kwargs)
        if result.status.value not in {"ready", "not_applicable"}:
            raise RuntimeError(result.error_code or result.status.value)
        if result.todo.status is TodoStatus.NOT_STARTED:
            return replace(result.todo, status=TodoStatus.IN_PROGRESS)
        return result.todo


class _Resources:
    def can_start(self, todo: TodoRecord) -> bool:
        return True


class _Cache:
    def __init__(
        self,
        *,
        token: str | None = "lease-token",
        renew_result: bool = True,
        renew_error: Exception | None = None,
    ) -> None:
        self.token = token
        self.renew_result = renew_result
        self.renew_error = renew_error
        self.acquire_calls: list[tuple[str, int]] = []
        self.renew_calls: list[tuple[str, str, int]] = []
        self.release_calls: list[tuple[str, str]] = []

    def acquire_lock_strict(self, lock_key: str, ttl: int):
        self.acquire_calls.append((lock_key, ttl))
        return self.token

    def renew_lock_strict(self, lock_key: str, token: str, ttl: int):
        self.renew_calls.append((lock_key, token, ttl))
        if self.renew_error is not None:
            raise self.renew_error
        return self.renew_result

    def release_lock(self, lock_key: str, token: str):
        self.release_calls.append((lock_key, token))
        return True


@pytest.mark.asyncio
async def test_todo_scheduler_only_uses_product_runtime_and_receiver_actor_scope():
    repository = _Repository(
        {
            TodoStatus.NOT_STARTED: (_todo("p1", TodoStatus.NOT_STARTED),),
            TodoStatus.IN_PROGRESS: (_todo("i1", TodoStatus.IN_PROGRESS),),
            TodoStatus.PENDING_ACTION: (
                _todo("a1", TodoStatus.PENDING_ACTION, owner_id=""),
            ),
        }
    )
    creation = _Creation()
    scheduler = TodoScheduler(repository, creation, _Cache(), _config(), _Resources())

    result = await scheduler.run_once()

    assert result["status"] == "executed"
    assert result["processed"] == 3
    assert repository.list_calls == [
        (TodoStatus.NOT_STARTED, 50),
        (TodoStatus.IN_PROGRESS, 50),
        (TodoStatus.PENDING_ACTION, 50),
    ]
    assert [call["todo_id"] for call in creation.calls] == ["p1", "i1", "a1"]
    assert [call["actor_id"] for call in creation.calls] == [
        "owner_1",
        "owner_1",
        "creator_1",
    ]
    assert repository.transition_calls == []


@pytest.mark.asyncio
async def test_todo_scheduler_rejects_invalid_product_runtime():
    repository = _Repository(
        {TodoStatus.NOT_STARTED: (_todo("bad", TodoStatus.NOT_STARTED),)}
    )
    creation = _Creation(status=TodoProductColletStatus.BINDING_CONFLICT)
    scheduler = TodoScheduler(repository, creation, _Cache(), _config(), _Resources())

    result = await scheduler.run_once()

    assert result["errors"] == 1
    assert repository.transition_calls == []


@pytest.mark.asyncio
async def test_todo_scheduler_keeps_one_todo_failure_from_stopping_the_batch():
    repository = _Repository(
        {
            TodoStatus.NOT_STARTED: tuple(
                _todo(f"p{index}", TodoStatus.NOT_STARTED) for index in range(1, 3)
            )
        }
    )
    creation = _Creation(failures={"p1"})
    scheduler = TodoScheduler(repository, creation, _Cache(), _config(), _Resources())

    result = await scheduler.run_once()

    assert result["processed"] == 2
    assert result["errors"] == 1
    assert len(creation.calls) == 2
    assert repository.transition_calls == []


@pytest.mark.asyncio
async def test_todo_scheduler_lock_held_skips_work():
    repository = _Repository(
        {TodoStatus.NOT_STARTED: (_todo("p1", TodoStatus.NOT_STARTED),)}
    )
    creation = _Creation()
    cache = _Cache(token=None)
    scheduler = TodoScheduler(repository, creation, cache, _config(), _Resources())

    result = await scheduler.run_once()

    assert result == {"status": "lock_held", "errors": 0}
    assert creation.calls == []
    assert cache.acquire_calls == [("todo:scheduler", 30)]


@pytest.mark.asyncio
async def test_todo_scheduler_lease_loss_stops_remaining_work():
    repository = _Repository(
        {
            TodoStatus.NOT_STARTED: tuple(
                _todo(f"p{index}", TodoStatus.NOT_STARTED) for index in range(1, 3)
            )
        }
    )
    creation = _Creation(delay=0.05)
    cache = _Cache(renew_result=False)
    scheduler = TodoScheduler(repository, creation, cache, _config(heartbeat=0.01), _Resources())
    result = await scheduler.run_once()
    assert result["status"] == "lease_lost"
    assert len(creation.calls) == 1
    assert cache.renew_calls
    assert cache.release_calls == [("todo:scheduler", "lease-token")]


@pytest.mark.asyncio
async def test_todo_scheduler_disabled_lifecycle_does_not_start_loop():
    scheduler = TodoScheduler(_Repository(), _Creation(), _Cache(), _config(), _Resources())
    await scheduler.startup()
    await scheduler.shutdown()
    assert scheduler._loop_task is None


@pytest.mark.asyncio
async def test_todo_scheduler_enabled_lifecycle_starts_and_shuts_down_loop():
    scheduler = TodoScheduler(
        _Repository(), _Creation(), _Cache(), _config(enabled=True), _Resources()
    )
    await scheduler.startup()
    assert scheduler._loop_task is not None
    await scheduler.shutdown()
    assert scheduler._loop_task is None


@pytest.mark.asyncio
async def test_todo_scheduler_loop_survives_one_failed_tick(monkeypatch):
    scheduler = TodoScheduler(_Repository(), _Creation(), _Cache(), _config(), _Resources())
    calls = 0

    async def no_sleep(_delay: float) -> None:
        return None

    async def run_once() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise Forbidden("one bad tick")
        scheduler._started = False
        return {"status": "executed"}

    monkeypatch.setattr(
        "agentclaw.community.core.task.todos.scheduler.asyncio.sleep",
        no_sleep,
    )
    monkeypatch.setattr(scheduler, "run_once", run_once)
    scheduler._started = True

    await scheduler._loop()

    assert calls == 2


@pytest.mark.asyncio
async def test_lease_lost_during_resource_check_does_not_start_todo():
    import time

    class SlowResources:
        def can_start(self, todo):
            time.sleep(0.05)
            return True

    repository = _Repository({TodoStatus.NOT_STARTED: (_todo("p1", TodoStatus.NOT_STARTED),)})
    creation = _Creation()
    cache = _Cache(renew_result=False)
    scheduler = TodoScheduler(repository, creation, cache, _config(heartbeat=0.01), SlowResources())

    result = await scheduler.run_once()
    assert result["status"] == "lease_lost"
    assert creation.calls == []
