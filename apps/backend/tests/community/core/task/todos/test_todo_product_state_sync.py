from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ClarificationRecord,
    SessionRoute,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    RolloutList,
)
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamGateFailureAction,
    BotTeamNode,
    BotTeamRevisionRecord,
)
from agentclaw.community.core.task.todos.errors import TodoStateConflictError
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteractionDeliveryState,
)
from agentclaw.community.core.task.todos.notification_models import (
    TodoNotificationEvent,
    build_todo_notification_delivery_key,
    TodoNotificationPublishResult,
    TodoNotificationPublishStatus,
    TodoNotificationType,
)
from agentclaw.community.core.task.todos.product_state_sync_models import (
    TodoProductStateSyncResult,
)
from agentclaw.community.core.task.todos.product_state_sync_scheduler import (
    TodoProductStateSyncScheduler,
)
from agentclaw.community.core.task.todos.product_state_sync_service import (
    TodoProductStateSyncService,
)
from agentclaw.community.core.task.todos.stage_models import TodoPendingActionKind
from agentclaw.community.di.todo_config import TodoStateSyncConfig

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def _todo(**overrides: Any) -> TodoRecord:
    values: dict[str, Any] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Implement feature",
        "description": "",
        "bot_id": "bot_team_1",
        "bot_name": "Coding team",
        "status": TodoStatus.IN_PROGRESS,
        "collab_context_id": None,
        "created_by": "creator_1",
        "created_at": NOW,
        "updated_at": NOW,
        "owner_id": "owner_1",
        "product_collet_id": 22,
    }
    values.update(overrides)
    return TodoRecord(**values)


def _runtime_stage(status: StatusEnum) -> StageRollout:
    return StageRollout(
        name="stage_1",
        stage_rollout_id=1001,
        status=status,
        assignee_type="bot",
        assignee_uuid="bot_1",
        input="Execute stage",
        session_id="session_1",
        artifacts=[],
        acceptances=[],
        error_msg="timeout" if status is StatusEnum.RUN_FAILED else "",
    )


def _rollouts(stage: StageRollout) -> list[ColletRollout]:
    return [ColletRollout(22, 501, [stage], "todo snapshot", StatusEnum.RUNNING)]


def _clarification() -> ClarificationRecord:
    return ClarificationRecord(
        event_ref="evt_" + "a" * 32,
        stage_rollout_id=1001,
        todo_id="todo_1",
        question="是否沿用旧接口？",
        context="需求存在两种可行解释",
        route=SessionRoute(
            provider="baas",
            session_id="session_1",
            bot_id="bot_1",
            owner_id="owner_1",
            lifecycle_stage="running",
            run_id="run_1",
        ),
    )


class _Repository:
    def __init__(self, todo: TodoRecord, *, conflict: bool = False) -> None:
        self.todo = todo
        self.conflict = conflict
        self.listed_statuses: tuple[TodoStatus, ...] | None = None
        self.transitions: list[dict[str, Any]] = []

    def list_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        if limit < 1:
            raise ValidationError("batch_size must be positive")
        eligible = (self.todo,) if self.todo.status in statuses else ()
        self.listed_statuses = statuses
        return tuple(
            todo for todo in eligible if todo.todo_id not in excluded_todo_ids
        )[:limit]

    def transition_status(self, **kwargs: Any) -> TodoRecord:
        self.transitions.append(kwargs)
        if self.conflict:
            raise TodoStateConflictError("todo advanced")
        self.todo = replace(self.todo, status=kwargs["new_status"])
        return self.todo

    def project_product_state(self, **kwargs: Any) -> TodoRecord:
        self.transitions.append(kwargs)
        if self.conflict:
            raise TodoStateConflictError("todo advanced")
        self.todo = replace(
            self.todo,
            status=kwargs["new_status"],
            pending_action_kind=kwargs["pending_action_kind"],
            state_reason=kwargs["state_reason"],
        )
        return self.todo

    def get_todo(self, *, todo_id: str) -> TodoRecord:
        return self.todo


class _PagedRepository:
    def __init__(self, todos: tuple[TodoRecord, ...]) -> None:
        self.todos = todos
        self.list_calls: list[tuple[str, ...]] = []

    def list_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        self.list_calls.append(excluded_todo_ids)
        eligible = tuple(todo for todo in self.todos if todo.status in statuses)
        return tuple(
            todo for todo in eligible if todo.todo_id not in excluded_todo_ids
        )[:limit]


class _ProductProfiles:
    def __init__(
        self,
        rollouts: list[ColletRollout],
        clarification: ClarificationRecord | None = None,
    ) -> None:
        self.rollouts = rollouts
        self.clarification = clarification
        self.calls: list[dict[str, Any]] = []
        self.clarification_calls: list[int] = []

    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> list[ColletRollout]:
        self.calls.append({"collet_id": collet_id, "all_rollout": all_rollout})
        return RolloutList(self.rollouts, 4, self.rollouts[-1].rollout_id, False)

    async def query_open_clarification(
        self, stage_rollout_id: int
    ) -> ClarificationRecord | None:
        self.clarification_calls.append(stage_rollout_id)
        return self.clarification


class _Notifications:
    def __init__(
        self,
        status: TodoNotificationPublishStatus = TodoNotificationPublishStatus.PUBLISHED,
        *,
        fail_for: tuple[str, ...] = (),
    ) -> None:
        self.status = status
        self.fail_for = set(fail_for)
        self.events: list[TodoNotificationEvent] = []

    def publish(self, event: TodoNotificationEvent) -> TodoNotificationPublishResult:
        self.events.append(event)
        if event.recipient_id in self.fail_for:
            return TodoNotificationPublishResult(
                TodoNotificationPublishStatus.FAILED, "boom"
            )
        return TodoNotificationPublishResult(self.status, None)


class _BotTeams:
    def __init__(
        self,
        action: BotTeamGateFailureAction | None = None,
    ) -> None:
        self.action = action

    def get_pinned_bot_team_revision(
        self,
        *,
        bot_team_id: str,
        bot_team_revision_id: str,
    ) -> BotTeamRevisionRecord:
        if self.action is None:
            raise RuntimeError("Bot team policy unavailable")
        assert bot_team_id == "todo_tpl_1"
        assert bot_team_revision_id == "todo_tplv_1"
        return BotTeamRevisionRecord(
            bot_team_revision_id="todo_tplv_1",
            bot_team_id="todo_tpl_1",
            revision_no=1,
            name="Coding team",
            description="",
            nodes=(
                BotTeamNode(
                    code="stage_1",
                    name="开发",
                    bot_ids=("bot_1",),
                    approval_required=False,
                    completion_gate="tests pass",
                    gate_failure_action=self.action,
                ),
            ),
            definition_hash="a" * 64,
            created_by="creator_1",
            published_by="creator_1",
            published_at=NOW,
            created_at=NOW,
            updated_at=NOW,
            product_profile_id=55,
        )


class _Interactions:
    def __init__(
        self,
        state: TodoProductInteractionDeliveryState = TodoProductInteractionDeliveryState.FAILED,
    ) -> None:
        self.state = state
        self.calls: list[dict[str, Any]] = []

    async def submit_gate_failure(
        self, **kwargs: Any
    ) -> TodoProductInteractionDeliveryState:
        self.calls.append(kwargs)
        return self.state


class _Followers:
    def __init__(self, user_ids: tuple[str, ...] = ()) -> None:
        self.user_ids = user_ids
        self.calls: list[str] = []

    def list_active_followers(self, *, todo_id: str):
        self.calls.append(todo_id)
        return tuple(
            SimpleNamespace(user_id=user_id) for user_id in self.user_ids
        )


class _SpaceAccess:
    def __init__(self, denied: tuple[str, ...] = ()) -> None:
        self.denied = set(denied)

    def require_space_member(self, *, space_id: int, user_id: str, env=None):
        if user_id in self.denied:
            raise PermissionError("not a space member")
        return (SimpleNamespace(id=space_id), SimpleNamespace(user_id=user_id))


class _Cache:
    def __init__(self, token: str | None = "lease") -> None:
        self.token = token
        self.released: list[tuple[str, str]] = []

    def acquire_lock_strict(self, key: str, ttl: int) -> str | None:
        assert key == "todo:product-state-sync"
        assert ttl == 240
        return self.token

    def release_lock(self, key: str, token: str) -> bool:
        self.released.append((key, token))
        return True


def _service(
    repository: _Repository,
    rollouts: list[ColletRollout],
    notifications: _Notifications | None = None,
    *,
    bot_teams: _BotTeams | None = None,
    interactions: _Interactions | None = None,
    clarification: ClarificationRecord | None = None,
    followers: _Followers | None = None,
    space_access: _SpaceAccess | None = None,
) -> tuple[
    TodoProductStateSyncService,
    _ProductProfiles,
    _Notifications,
]:
    products = _ProductProfiles(rollouts, clarification)
    publisher = notifications or _Notifications()
    return (
        TodoProductStateSyncService(
            todos=repository,
            product_profiles=products,
            notifications=publisher,
            bot_teams=bot_teams or _BotTeams(),
            interactions=interactions or _Interactions(),
            followers=followers or _Followers(),
            space_access=space_access or _SpaceAccess(),
        ),
        products,
        publisher,
    )


@pytest.mark.asyncio
async def test_state_sync_processes_all_active_product_todos_across_batches() -> None:
    repository = _PagedRepository(
        (
            _todo(todo_id="todo_1", product_collet_id=22),
            _todo(todo_id="todo_2", product_collet_id=23),
        )
    )
    service, products, _notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.CREATE)),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=1)

    assert failures == ()
    assert summary == {
        "inspected": 2,
        "transitioned": 0,
        "delivery_attempts": 0,
        "delivery_succeeded": 0,
        "delivery_skipped": 0,
        "failed": 0,
    }
    assert repository.list_calls == [(), ("todo_1",), ("todo_1", "todo_2")]
    assert products.calls == [
        {"collet_id": 22, "all_rollout": True},
        {"collet_id": 23, "all_rollout": True},
    ]


@pytest.mark.parametrize(
    ("status", "target", "notification_type"),
    [
        (
            StatusEnum.RUN_FAILED,
            TodoStatus.INTERRUPTED,
            TodoNotificationType.EXECUTION_INTERRUPTED,
        ),
        (
            StatusEnum.RUN_FINISHED,
            TodoStatus.PENDING_ACTION,
            TodoNotificationType.HUMAN_ACTION_REQUIRED,
        ),
        (
            StatusEnum.REVIEWING,
            TodoStatus.PENDING_ACTION,
            TodoNotificationType.HUMAN_ACTION_REQUIRED,
        ),
        (
            StatusEnum.ACCEPTANCE_FAILED,
            TodoStatus.PENDING_ACTION,
            TodoNotificationType.VERIFICATION_REQUIRED,
        ),
        (
            StatusEnum.ACCEPTANCE_SUCCEED,
            TodoStatus.COMPLETED,
            TodoNotificationType.TODO_COMPLETED,
        ),
    ],
)
@pytest.mark.asyncio
async def test_state_sync_persists_runtime_fact_and_notifies_owner(
    status: StatusEnum,
    target: TodoStatus,
    notification_type: TodoNotificationType,
) -> None:
    repository = _Repository(_todo())
    stage = _runtime_stage(status)
    service, products, notifications = _service(repository, _rollouts(stage))

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary == {
        "inspected": 1,
        "transitioned": 1,
        "delivery_attempts": 1,
        "delivery_succeeded": 1,
        "delivery_skipped": 0,
        "failed": 0,
    }
    assert failures == ()
    assert repository.listed_statuses == (
        TodoStatus.IN_PROGRESS,
        TodoStatus.PENDING_ACTION,
        TodoStatus.INTERRUPTED,
    )
    assert repository.transitions == [
        {
            "todo_id": "todo_1",
            "expected_status": TodoStatus.IN_PROGRESS,
            "new_status": target,
            "pending_action_kind": None,
            "state_reason": None,
        }
    ]
    event = notifications.events[0]
    assert event.notification_type is notification_type
    assert event.recipient_id == "owner_1"
    assert event.summary == (
        "timeout" if status is StatusEnum.RUN_FAILED else f"阶段状态：{status.value}"
    )
    assert products.calls == [{"collet_id": 22, "all_rollout": True}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [StatusEnum.CREATE, StatusEnum.RUNNING],
)
async def test_state_sync_does_not_notify_for_running_stages(
    status: StatusEnum,
) -> None:
    repository = _Repository(_todo())
    service, products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(status)),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary == {
        "inspected": 1,
        "transitioned": 0,
        "delivery_attempts": 0,
        "delivery_succeeded": 0,
        "delivery_skipped": 0,
        "failed": 0,
    }
    assert failures == ()
    assert repository.transitions == []
    assert products.calls == [{"collet_id": 22, "all_rollout": True}]
    assert notifications.events == []


@pytest.mark.asyncio
async def test_reviewing_clarification_projects_requirement_confirmation() -> None:
    repository = _Repository(_todo())
    service, products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.REVIEWING)),
        clarification=_clarification(),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert failures == ()
    assert summary["transitioned"] == 1
    assert repository.todo.status is TodoStatus.PENDING_ACTION
    assert repository.todo.pending_action_kind == (
        TodoPendingActionKind.REQUIREMENT_CONFIRMATION.value
    )
    assert repository.todo.state_reason == "需求确认中"
    assert products.clarification_calls == [1001]
    assert len(notifications.events) == 1


@pytest.mark.asyncio
async def test_reviewing_without_clarification_keeps_normal_projection() -> None:
    repository = _Repository(_todo())
    service, products, _notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.REVIEWING)),
    )

    await service.execute_once(now=NOW, batch_size=50)

    assert repository.todo.status is TodoStatus.PENDING_ACTION
    assert repository.todo.pending_action_kind is None
    assert repository.todo.state_reason is None
    assert products.clarification_calls == [1001]


@pytest.mark.asyncio
async def test_same_pending_status_backfills_clarification_reason() -> None:
    repository = _Repository(_todo(status=TodoStatus.PENDING_ACTION))
    service, _products, _notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.REVIEWING)),
        clarification=_clarification(),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert failures == ()
    assert summary["transitioned"] == 1
    assert repository.transitions == [
        {
            "todo_id": "todo_1",
            "expected_status": TodoStatus.PENDING_ACTION,
            "new_status": TodoStatus.PENDING_ACTION,
            "pending_action_kind": "requirement_confirmation",
            "state_reason": "需求确认中",
        }
    ]


@pytest.mark.asyncio
async def test_running_after_clarification_clears_requirement_reason() -> None:
    repository = _Repository(
        _todo(
            status=TodoStatus.PENDING_ACTION,
            pending_action_kind="requirement_confirmation",
            state_reason="需求确认中",
        )
    )
    service, products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUNNING)),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert failures == ()
    assert summary["transitioned"] == 1
    assert repository.todo.status is TodoStatus.IN_PROGRESS
    assert repository.todo.pending_action_kind is None
    assert repository.todo.state_reason is None
    assert products.clarification_calls == []
    assert notifications.events == []


@pytest.mark.asyncio
async def test_targeted_sync_reconciles_one_active_product_todo() -> None:
    repository = _Repository(_todo())
    stage = _runtime_stage(StatusEnum.RUN_FAILED)
    service, products, notifications = _service(repository, _rollouts(stage))
    before = repository.todo

    result = await service.sync_todo(todo=before, now=NOW)

    assert result == TodoProductStateSyncResult(
        todo_id="todo_1",
        synced=True,
        transitioned=True,
        notification_status=TodoNotificationPublishStatus.PUBLISHED,
    )
    assert repository.listed_statuses is None
    assert repository.transitions == [
        {
            "todo_id": "todo_1",
            "expected_status": TodoStatus.IN_PROGRESS,
            "new_status": TodoStatus.INTERRUPTED,
            "pending_action_kind": None,
            "state_reason": None,
        }
    ]
    assert products.calls == [{"collet_id": 22, "all_rollout": True}]
    assert notifications.events[0].recipient_id == "owner_1"


@pytest.mark.asyncio
async def test_targeted_sync_ignores_inactive_and_unbound_todos() -> None:
    repository = _Repository(_todo(status=TodoStatus.COMPLETED, product_collet_id=None))
    service, products, notifications = _service(
        repository, _rollouts(_runtime_stage(StatusEnum.RUN_FAILED))
    )

    result = await service.sync_todo(todo=repository.todo, now=NOW)

    assert result == TodoProductStateSyncResult(
        todo_id="todo_1",
        synced=False,
        transitioned=False,
        notification_status=None,
    )
    assert products.calls == []
    assert notifications.events == []


@pytest.mark.asyncio
async def test_state_sync_falls_back_to_creator_for_notification_recipient() -> None:
    repository = _Repository(_todo(owner_id="", created_by="creator_1"))
    service, _products, notifications = _service(
        repository, _rollouts(_runtime_stage(StatusEnum.RUN_FAILED))
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary["delivery_attempts"] == 1
    assert summary["delivery_succeeded"] == 1
    assert summary["delivery_skipped"] == 0
    assert failures == ()
    assert notifications.events[0].recipient_id == "creator_1"


@pytest.mark.asyncio
async def test_state_sync_counts_skipped_notification_delivery() -> None:
    repository = _Repository(_todo())
    service, _products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FAILED)),
        _Notifications(TodoNotificationPublishStatus.SKIPPED),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary["delivery_attempts"] == 1
    assert summary["delivery_succeeded"] == 0
    assert summary["delivery_skipped"] == 1
    assert summary["failed"] == 0
    assert failures == ()
    assert len(notifications.events) == 1


@pytest.mark.asyncio
async def test_state_sync_reads_owner_actor_with_product_collet() -> None:
    todo = _todo(owner_id="", product_collet_id=None)
    repository = _Repository(todo)
    service, products, notifications = _service(
        repository, _rollouts(_runtime_stage(StatusEnum.RUN_FAILED))
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary["inspected"] == 1
    assert summary["transitioned"] == 0
    assert summary["delivery_attempts"] == 0
    assert products.calls == []
    assert notifications.events == []
    assert failures == ()


@pytest.mark.asyncio
async def test_state_sync_keeps_current_pending_state_and_retries_delivery() -> None:
    repository = _Repository(_todo(status=TodoStatus.PENDING_ACTION))
    service, _products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FINISHED)),
        _Notifications(TodoNotificationPublishStatus.ALREADY_PUBLISHED),
    )

    summary, _failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary["transitioned"] == 0
    assert summary["delivery_attempts"] == 1
    assert repository.transitions == []
    assert len(notifications.events) == 1


@pytest.mark.asyncio
async def test_state_sync_conflict_does_not_notify_unless_target_matches() -> None:
    repository = _Repository(
        replace(
            _todo(status=TodoStatus.INTERRUPTED),
            product_collet_id=22,
        ),
        conflict=True,
    )
    repository.todo = _todo(status=TodoStatus.INTERRUPTED)
    service, _products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FAILED)),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary == {
        "inspected": 1,
        "transitioned": 0,
        "delivery_attempts": 1,
        "delivery_succeeded": 1,
        "delivery_skipped": 0,
        "failed": 0,
    }
    assert failures == ()
    assert repository.transitions == []
    assert len(notifications.events) == 1


@pytest.mark.asyncio
async def test_state_sync_failure_is_recorded_for_delivery_retry() -> None:
    repository = _Repository(_todo(status=TodoStatus.IN_PROGRESS))
    service, _products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FAILED)),
        _Notifications(TodoNotificationPublishStatus.FAILED),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert summary["failed"] == 1
    assert failures == ("todo_1",)
    assert len(notifications.events) == 1


def test_state_sync_scheduler_runs_under_the_distributed_lease() -> None:
    repository = _Repository(_todo())
    stage = _runtime_stage(StatusEnum.RUN_FAILED)
    service, _products, _notifications = _service(repository, _rollouts(stage))
    cache = _Cache()
    scheduler = TodoProductStateSyncScheduler(
        service,
        cache,
        TodoStateSyncConfig(
            enabled=True,
            interval=60,
            interval_jitter=0,
            batch_size=50,
            lock_ttl=240,
        ),
    )

    result = asyncio.run(scheduler.run_once())

    assert result["status"] == "executed"
    assert result["inspected"] == 1
    assert result["failed_todos"] == []
    assert repository.transitions
    assert cache.released == [("todo:product-state-sync", "lease")]


def test_state_sync_scheduler_skips_work_when_lock_held() -> None:
    repository = _Repository(_todo())
    stage = _runtime_stage(StatusEnum.RUN_FAILED)
    service, _products, notifications = _service(repository, _rollouts(stage))
    scheduler = TodoProductStateSyncScheduler(
        service,
        _Cache(token=None),
        TodoStateSyncConfig(
            enabled=True,
            interval=60,
            interval_jitter=0,
            batch_size=50,
            lock_ttl=240,
        ),
    )

    assert asyncio.run(scheduler.run_once()) == {"status": "lock_held"}
    assert notifications.events == []


@pytest.mark.asyncio
async def test_automated_gate_failure_replans_without_human_notification() -> None:
    repository = _Repository(
        _todo(
            template_id="todo_tpl_1",
            template_version_id="todo_tplv_1",
        )
    )
    stage = replace(
        _runtime_stage(StatusEnum.ACCEPTANCE_FAILED),
        acceptances=[AcceptanceResult("tests pass", False, "tests failed")],
    )
    interactions = _Interactions(TodoProductInteractionDeliveryState.SUCCEEDED)
    service, _products, notifications = _service(
        repository,
        _rollouts(stage),
        bot_teams=_BotTeams(BotTeamGateFailureAction.AUTOMATED_REPLAN),
        interactions=interactions,
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert failures == ()
    assert summary["delivery_attempts"] == 0
    assert repository.transitions == []
    assert notifications.events == []
    assert interactions.calls == [
        {
            "todo_id": "todo_1",
            "actor_id": "owner_1",
            "stage_rollout_id": 1001,
            "feedback": (
                "stage_1门禁未通过，我收到了以下反馈：\n"
                "- tests failed\n"
                "请根据反馈调整执行方案并重新执行。"
            ),
        }
    ]


@pytest.mark.asyncio
async def test_automated_gate_failure_defers_while_submission_is_delivered() -> None:
    repository = _Repository(
        _todo(
            template_id="todo_tpl_1",
            template_version_id="todo_tplv_1",
        )
    )
    stage = replace(
        _runtime_stage(StatusEnum.ACCEPTANCE_FAILED),
        acceptances=[AcceptanceResult("tests pass", False, "tests failed")],
    )
    interactions = _Interactions(TodoProductInteractionDeliveryState.SENDING)
    service, _products, notifications = _service(
        repository,
        _rollouts(stage),
        bot_teams=_BotTeams(BotTeamGateFailureAction.AUTOMATED_REPLAN),
        interactions=interactions,
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert failures == ()
    assert summary == {
        "inspected": 1,
        "transitioned": 0,
        "delivery_attempts": 0,
        "delivery_succeeded": 0,
        "delivery_skipped": 0,
        "failed": 0,
    }
    assert repository.transitions == []
    assert notifications.events == []
    assert interactions.calls == [
        {
            "todo_id": "todo_1",
            "actor_id": "owner_1",
            "stage_rollout_id": 1001,
            "feedback": (
                "stage_1门禁未通过，我收到了以下反馈：\n"
                "- tests failed\n"
                "请根据反馈调整执行方案并重新执行。"
            ),
        }
    ]


@pytest.mark.asyncio
async def test_automated_gate_failure_falls_back_to_human_when_replan_fails() -> None:
    repository = _Repository(
        _todo(
            template_id="todo_tpl_1",
            template_version_id="todo_tplv_1",
        )
    )
    stage = replace(
        _runtime_stage(StatusEnum.ACCEPTANCE_FAILED),
        acceptances=[AcceptanceResult("tests pass", False, "tests failed")],
    )
    service, _products, notifications = _service(
        repository,
        _rollouts(stage),
        bot_teams=_BotTeams(BotTeamGateFailureAction.AUTOMATED_REPLAN),
        interactions=_Interactions(TodoProductInteractionDeliveryState.FAILED),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=50)

    assert failures == ()
    assert summary["delivery_attempts"] == 1
    assert repository.todo.status is TodoStatus.PENDING_ACTION
    assert notifications.events[0].notification_type is (
        TodoNotificationType.VERIFICATION_REQUIRED
    )


@pytest.mark.asyncio
async def test_state_sync_fans_out_to_owner_and_active_followers_once() -> None:
    repository = _Repository(_todo(owner_id="owner_1", created_by="owner_1"))
    followers = _Followers(("owner_1", "follower_1", "follower_2"))
    service, _products, notifications = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FINISHED)),
        followers=followers,
        space_access=_SpaceAccess(denied=("follower_2",)),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=10)

    assert failures == ()
    assert summary["delivery_attempts"] == 1
    recipients = [event.recipient_id for event in notifications.events]
    assert recipients == ["owner_1", "follower_1"]
    owner_event, follower_event = notifications.events
    base_delivery_key = build_todo_notification_delivery_key(
        todo_id=owner_event.todo_id,
        notification_type=owner_event.notification_type,
        rollout_revision=owner_event.rollout_revision,
        stage_rollout_id=owner_event.stage_rollout_id,
        action_version=owner_event.action_version,
    )
    assert owner_event.delivery_key == base_delivery_key
    assert follower_event.delivery_key == f"{base_delivery_key}:follower_1"


@pytest.mark.asyncio
async def test_state_sync_one_recipient_failure_does_not_block_others() -> None:
    repository = _Repository(_todo(owner_id="owner_1", created_by="owner_1"))
    notifications = _Notifications(fail_for=("follower_1",))
    service, _products, _publisher = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FINISHED)),
        notifications=notifications,
        followers=_Followers(("follower_1", "follower_2")),
    )

    summary, failures = await service.execute_once(now=NOW, batch_size=10)

    assert failures == ("todo_1",)
    assert summary["delivery_attempts"] == 1
    assert [event.recipient_id for event in notifications.events] == [
        "owner_1",
        "follower_1",
        "follower_2",
    ]


@pytest.mark.asyncio
async def test_state_sync_canceled_follower_is_not_notified() -> None:
    repository = _Repository(_todo(owner_id="owner_1", created_by="owner_1"))
    followers = _Followers(("follower_1",))
    notifications = _Notifications()
    service, _products, _publisher = _service(
        repository,
        _rollouts(_runtime_stage(StatusEnum.RUN_FINISHED)),
        notifications=notifications,
        followers=followers,
    )

    await service.execute_once(now=NOW, batch_size=10)
    assert [event.recipient_id for event in notifications.events] == [
        "owner_1",
        "follower_1",
    ]

    notifications.events.clear()
    followers.user_ids = ()
    await service.execute_once(now=NOW, batch_size=10)
    assert [event.recipient_id for event in notifications.events] == ["owner_1"]
