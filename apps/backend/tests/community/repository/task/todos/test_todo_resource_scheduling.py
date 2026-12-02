"""Real SQL admission/count/FIFO coverage; external runtime is a recording fake."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoModel,
)
from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
    TodoRepository,
)
from agentclaw.community.core.task.task_config.repository import TaskConfigRepository
from agentclaw.community.core.task.task_config.service import TaskConfigService
from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.resource_control import TodoResourceControl
from agentclaw.community.core.task.todos.scheduler import TodoScheduler
from agentclaw.community.di.todo_config import TodoSchedulerConfig
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env


class _Cache:
    def acquire_lock_strict(self, key, ttl):
        return "token"

    def renew_lock_strict(self, key, token, ttl):
        return True

    def release_lock(self, key, token):
        return True


class _Creation:
    def __init__(self, repo, *, failures=()):
        self.repo, self.failures = repo, failures
        self.started = []
        self.calls = []

    async def start_product_todo(self, *, todo_id, actor_id):
        self.calls.append(todo_id)
        if todo_id in self.failures:
            raise RuntimeError("runtime unavailable")
        todo = self.repo.get_todo(todo_id=todo_id)
        if todo.status is not TodoStatus.NOT_STARTED:
            return todo
        self.started.append(todo_id)
        self.repo.bind_product_collet(
            todo_id=todo_id, product_collet_id=len(self.started)
        )
        return self.repo.transition_status(
            todo_id=todo_id,
            expected_status=TodoStatus.NOT_STARTED,
            new_status=TodoStatus.IN_PROGRESS,
        )


def _seed(db, repo, *, team="team_1", status=TodoStatus.NOT_STARTED, age=0, **changes):
    todo = repo.create_todo(
        space_id=7,
        title="Task",
        description="",
        bot_id="bot_1",
        bot_name="Bot",
        created_by="user_1",
    )
    with db.orm_session() as session:
        row = session.query(TodoModel).filter_by(todo_id=todo.todo_id).one()
        row.template_id = team
        row.status = status.value
        row.gmt_create = datetime(2026, 12, 1) - timedelta(minutes=age)
        for key, value in changes.items():
            setattr(row, key, value)
        return row.to_record()


def _limit(configs, team, value):
    TaskConfigService(configs).set_config(
        config_name=f"todo_max_run_nums_{team}",
        config_type="single_string",
        config_value=str(value),
        env=get_current_env(),
    )


def _scheduler(db, repo, *, batch=50, failures=()):
    creation = _Creation(repo, failures=failures)
    scheduler = TodoScheduler(
        repo,
        creation,
        _Cache(),
        TodoSchedulerConfig(enabled=False, batch_size=batch),
        TodoResourceControl(repo, TaskConfigRepository(db), get_current_env()),
    )
    return scheduler, creation


def test_active_count_is_unbounded_status_exact_and_scope_isolated(db):
    repo = TodoRepository(db)
    for _ in range(51):
        _seed(db, repo, status=TodoStatus.IN_PROGRESS)
    _seed(
        db,
        repo,
        status=TodoStatus.PENDING_ACTION,
        template_version_id="another_revision",
    )
    for state in (
        TodoStatus.NOT_STARTED,
        TodoStatus.INTERRUPTED,
        TodoStatus.COMPLETED,
        TodoStatus.CANCELLED,
    ):
        _seed(db, repo, status=state)
    _seed(db, repo, team="other", status=TodoStatus.IN_PROGRESS)
    _seed(db, repo, status=TodoStatus.IN_PROGRESS, env="other-env")
    with avernet_tenant_scope("other-tenant"):
        _seed(db, repo, status=TodoStatus.IN_PROGRESS)
        assert repo.count_active_todos_by_template(template_id="team_1") == 1
    assert repo.count_active_todos_by_template(template_id="team_1") == 52


def test_scheduler_filters_before_limit_and_orders_by_creation_then_row_id(db):
    repo = TodoRepository(db)
    excluded = _seed(db, repo, team="full", age=30)
    newer = _seed(db, repo, team="available", age=5)
    older = _seed(db, repo, team="available", age=20)
    tied = _seed(db, repo, team="available", age=20)

    rows = repo.list_todos_by_status(
        status=TodoStatus.NOT_STARTED,
        limit=2,
        excluded_template_ids=("full",),
        excluded_todo_ids=(older.todo_id,),
    )
    assert [row.todo_id for row in rows] == [tied.todo_id, newer.todo_id]
    assert excluded.todo_id not in [row.todo_id for row in rows]


def test_product_projection_scan_pages_cover_every_eligible_todo(db):
    repo = TodoRepository(db)
    oldest = _seed(db, repo, status=TodoStatus.IN_PROGRESS, age=30, product_collet_id=1)
    middle = _seed(db, repo, status=TodoStatus.IN_PROGRESS, age=20, product_collet_id=2)
    newest = _seed(db, repo, status=TodoStatus.IN_PROGRESS, age=10, product_collet_id=3)
    _seed(db, repo, status=TodoStatus.PENDING_ACTION, age=40, product_collet_id=4)

    first_page = repo.list_product_todos_by_statuses(
        statuses=(TodoStatus.IN_PROGRESS,), limit=2, offset=0
    )
    second_page = repo.list_product_todos_by_statuses(
        statuses=(TodoStatus.IN_PROGRESS,), limit=2, offset=2
    )

    assert [row.todo_id for row in first_page] == [
        oldest.todo_id,
        middle.todo_id,
    ]
    assert [row.todo_id for row in second_page] == [newest.todo_id]


@pytest.mark.asyncio
async def test_only_oldest_waiting_team_todo_is_admitted_and_retried_next_tick(db):
    repo = TodoRepository(db)
    _limit(TaskConfigRepository(db), "team_1", 2)
    running = _seed(db, repo, status=TodoStatus.IN_PROGRESS, age=40)
    newer = _seed(db, repo, age=5)
    oldest = _seed(db, repo, age=20)
    scheduler, creation = _scheduler(db, repo)

    await scheduler.run_once()
    assert creation.started == [oldest.todo_id]
    assert repo.count_active_todos_by_template(template_id="team_1") == 2
    assert repo.get_todo(todo_id=newer.todo_id).status is TodoStatus.NOT_STARTED
    assert repo.get_todo(todo_id=newer.todo_id).product_collet_id is None

    repo.transition_status(
        todo_id=running.todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        new_status=TodoStatus.COMPLETED,
    )
    await scheduler.run_once()
    assert creation.started == [oldest.todo_id, newer.todo_id]
    assert repo.count_active_todos_by_template(template_id="team_1") == 2


@pytest.mark.asyncio
async def test_full_team_cannot_starve_other_teams_beyond_scan_batch(db):
    repo = TodoRepository(db)
    _limit(TaskConfigRepository(db), "full", 0)
    for age in range(10, 16):
        _seed(db, repo, team="full", age=age)
    first = _seed(db, repo, team="available", age=5)
    second = _seed(db, repo, team="available", age=1)
    scheduler, creation = _scheduler(db, repo, batch=2)

    await scheduler.run_once()
    assert creation.started == [first.todo_id, second.todo_id]
    assert repo.count_active_todos_by_template(template_id="full") == 0


@pytest.mark.asyncio
async def test_default_limit_counts_pending_action_and_does_not_gate_compensation(db):
    repo = TodoRepository(db)
    active = [_seed(db, repo, status=TodoStatus.IN_PROGRESS) for _ in range(9)]
    review = _seed(db, repo, status=TodoStatus.PENDING_ACTION)
    waiting = _seed(db, repo)
    scheduler, creation = _scheduler(db, repo)

    await scheduler.run_once()
    assert creation.started == []
    assert review.todo_id in creation.calls
    assert all(todo.todo_id in creation.calls for todo in active)
    assert waiting.todo_id not in creation.calls


@pytest.mark.asyncio
async def test_new_admissions_recheck_occupancy_and_teams_have_independent_limits(db):
    repo = TodoRepository(db)
    configs = TaskConfigRepository(db)
    _limit(configs, "one", 1)
    _limit(configs, "two", 2)
    one = [_seed(db, repo, team="one", age=20 - index) for index in range(3)]
    two = [_seed(db, repo, team="two", age=10 - index) for index in range(3)]
    single = _seed(db, repo, team="")
    scheduler, creation = _scheduler(db, repo)

    await scheduler.run_once()
    assert creation.started == [
        one[0].todo_id,
        two[0].todo_id,
        two[1].todo_id,
        single.todo_id,
    ]
    assert repo.count_active_todos_by_template(template_id="one") == 1
    assert repo.count_active_todos_by_template(template_id="two") == 2


@pytest.mark.asyncio
async def test_failed_start_does_not_consume_capacity_or_retry_in_the_same_tick(db):
    repo = TodoRepository(db)
    _limit(TaskConfigRepository(db), "team_1", 1)
    failed = _seed(db, repo, age=20)
    succeeds = _seed(db, repo, age=10)
    _seed(db, repo, age=1)
    scheduler, creation = _scheduler(db, repo, batch=3, failures=(failed.todo_id,))

    result = await scheduler.run_once()
    assert result["errors"] == 1
    assert creation.calls.count(failed.todo_id) == 1
    assert creation.started == [succeeds.todo_id]
    assert repo.get_todo(todo_id=failed.todo_id).status is TodoStatus.NOT_STARTED


@pytest.mark.asyncio
async def test_config_changes_are_seen_on_the_next_tick(db):
    repo = TodoRepository(db)
    configs = TaskConfigRepository(db)
    _limit(configs, "team_1", 0)
    waiting = _seed(db, repo)
    scheduler, creation = _scheduler(db, repo)
    await scheduler.run_once()
    assert creation.started == []
    _limit(configs, "team_1", 1)
    await scheduler.run_once()
    assert creation.started == [waiting.todo_id]


@pytest.mark.asyncio
async def test_invalid_team_config_fails_closed_without_blocking_other_teams(db):
    repo = TodoRepository(db)
    configs = TaskConfigRepository(db)
    TaskConfigService(configs).set_config(
        config_name="todo_max_run_nums_bad",
        config_type="single_string",
        config_value="invalid",
        env=get_current_env(),
    )
    bad = _seed(db, repo, team="bad", age=10)
    good = _seed(db, repo, team="good")
    scheduler, creation = _scheduler(db, repo)

    result = await scheduler.run_once()
    assert result["errors"] == 1
    assert creation.started == [good.todo_id]
    assert repo.get_todo(todo_id=bad.todo_id).product_collet_id is None


@pytest.mark.asyncio
async def test_default_limit_admits_ten_and_leaves_the_rest_unbound(db):
    repo = TodoRepository(db)
    waiting = [_seed(db, repo, age=20 - index) for index in range(12)]
    scheduler, creation = _scheduler(db, repo)

    await scheduler.run_once()
    assert creation.started == [todo.todo_id for todo in waiting[:10]]
    assert repo.count_active_todos_by_template(template_id="team_1") == 10
    assert all(
        repo.get_todo(todo_id=todo.todo_id).product_collet_id is None
        for todo in waiting[10:]
    )


@pytest.mark.asyncio
async def test_count_read_failure_prevents_new_collet_creation(db, monkeypatch):
    repo = TodoRepository(db)
    waiting = _seed(db, repo)
    scheduler, creation = _scheduler(db, repo)

    def count_failure(**kwargs):
        raise RuntimeError("count unavailable")

    monkeypatch.setattr(repo, "count_active_todos_by_template", count_failure)
    result = await scheduler.run_once()
    assert result["errors"] == 1
    assert creation.calls == []
    assert repo.get_todo(todo_id=waiting.todo_id).product_collet_id is None
