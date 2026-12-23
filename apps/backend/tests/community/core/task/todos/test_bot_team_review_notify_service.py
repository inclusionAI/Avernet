from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace
from uuid import UUID
from datetime import datetime, timezone
from typing import Any

import pytest

from agentclaw.community.core.spaces.models import SpaceType
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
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
from agentclaw.community.core.task.task_runner.client.ports import BotSendResult
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamNode,
    BotTeamRevisionRecord,
)
from agentclaw.community.core.task.todos.bot_team_review_notification_models import (
    TodoBotTeamReviewNotificationRecord,
    TodoBotTeamReviewNotificationState,
)
from agentclaw.community.core.task.todos.bot_team_review_notify_service import (
    TodoBotTeamReviewNotifyService,
    UnavailableTodoBotTeamReviewNotifyService,
)
from agentclaw.community.core.task.todos.models import TodoMode, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.source_models import TodoSourceInput


class _Rollouts(list):
    pass


_NOW = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)
_ARTIFACT = Artifact(
    type="text",
    name="验收结果",
    content=ArtifactContentText("需求已完成并验证通过。"),
)
_STAGE = StageRollout(
    name="develop",
    stage_rollout_id=123,
    status=StatusEnum.RUN_FINISHED,
    assignee_type="bot",
    assignee_uuid="bot_worker:worker_owner",
    input="develop",
    session_id="session-1",
    artifacts=[deepcopy(_ARTIFACT)],
    acceptances=[],
    error_msg="",
    created_at="2026-12-21T07:59:00Z",
    updated_at="2026-12-21T08:00:00Z",
)


def _todo(status: TodoStatus = TodoStatus.PENDING_ACTION) -> TodoRecord:
    return TodoRecord(
        todo_id="todo_1",
        space_id=7,
        title="需要验收",
        description="请审核当前节点产物。",
        bot_id="bot_worker",
        bot_name="Worker",
        status=status,
        collab_context_id=None,
        created_by="review_owner",
        created_at=_NOW,
        updated_at=_NOW,
        template_id="team_1",
        template_version_id="team_v1",
        product_collet_id=9,
        owner_id="review_owner",
        source_type="manual",
        source_url=None,
        mode=TodoMode.MANUAL,
    )


def _revision(review_bot_id: str | None = "bot_notify") -> BotTeamRevisionRecord:
    return BotTeamRevisionRecord(
        bot_team_revision_id="team_v1",
        bot_team_id="team_1",
        revision_no=2,
        name="Coding team",
        description="One reviewed node",
        nodes=(
            BotTeamNode(
                code="develop",
                name="开发",
                bot_ids=("bot_worker",),
                approval_required=True,
                completion_gate="实现完成",
                review_notify_bot_id=review_bot_id,
            ),
        ),
        definition_hash="a" * 64,
        created_by="admin",
        published_by="admin",
        published_at=_NOW,
        created_at=_NOW,
        updated_at=_NOW,
        product_profile_id=99,
    )


def _runtime(status: StatusEnum = StatusEnum.RUN_FINISHED):
    stage = replace(_STAGE, status=status, artifacts=[deepcopy(_ARTIFACT)])
    rollout = ColletRollout(
        collet_id=9,
        rollout_id=55,
        stages=[stage],
        content="todo",
        status=status,
    )
    result = _Rollouts([rollout])
    result.revision = 4
    result.current_rollout_id = 55
    result.stopped = False
    return result


class _Todos:
    def __init__(
        self,
        todos: tuple[TodoRecord, ...],
        sources: dict[str, TodoSourceInput] | None = None,
    ) -> None:
        self.todos = todos
        self.calls: list[dict[str, Any]] = []
        self.sources = sources if sources is not None else {
            "todo_1": TodoSourceInput(
                source_type="dima",
                container_id="project_1",
                item_id="1",
                url="https://project.example/dima/1",
            )
        }

    def list_product_todos_by_statuses(self, **kwargs):
        self.calls.append(kwargs)
        excluded = set(kwargs["excluded_todo_ids"])
        return tuple(item for item in self.todos if item.todo_id not in excluded)

    def get_source_binding(self, *, todo_id: str) -> TodoSourceInput | None:
        return self.sources.get(todo_id)


class _BotTeams:
    def __init__(self, revision: BotTeamRevisionRecord) -> None:
        self.revision = revision
        self.calls: list[dict[str, Any]] = []

    def get_pinned_bot_team_revision(self, **kwargs):
        self.calls.append(kwargs)
        return self.revision


class _Profiles:
    def __init__(self, runtime) -> None:
        self.runtime = runtime
        self.calls: list[Any] = []

    async def query_collet_rollout(self, collet_id: int, all_rollout: bool):
        self.calls.append((collet_id, all_rollout))
        return self.runtime


class _Spaces:
    def __init__(self, *, space_id: int = 7) -> None:
        self.space_id = space_id
        self.calls: list[Any] = []

    def require_space(self, **kwargs):
        self.calls.append(kwargs)
        del kwargs
        return SimpleNamespace(
            id=self.space_id,
            space_type=SpaceType.TEAM,
            personal_owner_id=None,
        )


class _Bots:
    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.calls: list[str] = []

    def list_live_by_bot_id(self, bot_id: str):
        self.calls.append(bot_id)
        if not self.available:
            return []
        return [
            {
                "bot_id": bot_id,
                "bot_name": f"name-{bot_id}",
                "owner_id": "bot_owner",
                "space_id": 7,
            }
        ]


class _FrontendUrl:
    def get(self) -> str:
        return "https://workbench.example"


class _Notifications:
    def __init__(self) -> None:
        self.states: dict[str, TodoBotTeamReviewNotificationRecord] = {}
        self.claims: list[str] = []

    def claim_notification(
        self,
        notification_id: str,
        todo_id: str,
        stage_rollout_id: int,
        review_bot_id: str,
        now: datetime,
    ):
        self.claims.append(notification_id)
        row = self.states.get(notification_id)
        if row is None:
            row = TodoBotTeamReviewNotificationRecord(
                notification_id=notification_id,
                todo_id=todo_id,
                stage_rollout_id=stage_rollout_id,
                review_bot_id=review_bot_id,
                state=TodoBotTeamReviewNotificationState.SENDING,
                attempt_count=1,
                last_error=None,
                last_attempt_at=now,
                delivered_at=None,
                created_at=now,
                updated_at=now,
            )
            self.states[notification_id] = row
            return SimpleNamespace(record=row, claimed=True)
        if row.state is TodoBotTeamReviewNotificationState.SENT:
            return SimpleNamespace(record=row, claimed=False)
        row = replace(
            row,
            state=TodoBotTeamReviewNotificationState.SENDING,
            attempt_count=row.attempt_count + 1,
            last_attempt_at=now,
            updated_at=now,
        )
        self.states[notification_id] = row
        return SimpleNamespace(record=row, claimed=True)

    def mark_sent(self, notification_id: str, now: datetime) -> None:
        row = self.states[notification_id]
        self.states[notification_id] = replace(
            row,
            state=TodoBotTeamReviewNotificationState.SENT,
            last_attempt_at=now,
            delivered_at=now,
            updated_at=now,
        )

    def mark_failed(self, notification_id: str, error: str, now: datetime) -> None:
        row = self.states[notification_id]
        self.states[notification_id] = replace(
            row,
            state=TodoBotTeamReviewNotificationState.FAILED,
            last_error=error,
            last_attempt_at=now,
            updated_at=now,
        )


class _BotPort:
    def __init__(self, fail: bool = False, run_id: str = "run_1") -> None:
        self.fail = fail
        self.run_id = run_id
        self.calls: list[dict[str, Any]] = []

    async def send_message(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("dispatch failed")
        return BotSendResult(run_id=self.run_id, session_id="session-notify")


def _service(
    *,
    todos: tuple[TodoRecord, ...],
    revision: BotTeamRevisionRecord | None = None,
    runtime=None,
    available_bots: bool = True,
    bot_port: _BotPort | None = None,
    notifications: _Notifications | None = None,
):
    return TodoBotTeamReviewNotifyService(
        todos=_Todos(todos),
        product_profiles=_Profiles(runtime or _runtime()),
        bot_teams=_BotTeams(revision or _revision()),
        spaces=_Spaces(),
        bots=_Bots(available=available_bots),
        frontend_url=_FrontendUrl(),
        bot_port=bot_port or _BotPort(),
        notifications=notifications or _Notifications(),
    )


@pytest.mark.asyncio
async def test_notifies_configured_space_bot_on_real_review_wait() -> None:
    bot_port = _BotPort()
    service = _service(todos=(_todo(),), bot_port=bot_port)

    summary = await service.execute_once(now=_NOW, batch_size=20)

    assert summary == {
        "inspected": 1,
        "candidates": 1,
        "sent": 1,
        "skipped": 0,
        "failed": 0,
        "failures": [],
    }
    assert len(bot_port.calls) == 1
    call = bot_port.calls[0]
    assert call["bot_id"] == "bot_notify:bot_owner"
    event = json.loads(call["message"])
    assert event["todo"]["todo_id"] == "todo_1"
    assert event["review"]["url"] == (
        "https://workbench.example/lab/todos/todo_1"
        "?focus=interaction&source=bot_team_review"
    )
    assert event["todo"]["content"] == "请审核当前节点产物。"
    assert event["todo"]["source_type"] == "dima"
    assert event["todo"]["source_url"] == "https://project.example/dima/1"
    assert event["team"]["bot_team_id"] == "team_1"
    assert event["stage"]["artifacts"] == [_ARTIFACT.to_dict()]
    assert event["review"]["bot_id"] == "bot_notify"
    assert UUID(call["message_id"]).version == 5
    assert call["metadata"]["sender_options"] == {"from": "bot_owner"}
    assert call["metadata"]["lifecycle_stage"] == "online"
    assert call["metadata"]["bot_team_review_required"]["stage_rollout_id"] == 123


@pytest.mark.asyncio
async def test_sent_notification_state_prevents_a_duplicate_send() -> None:
    bot_port = _BotPort()
    notifications = _Notifications()
    service = _service(
        todos=(_todo(),),
        bot_port=bot_port,
        notifications=notifications,
    )

    first = await service.execute_once(now=_NOW, batch_size=20)
    second = await service.execute_once(now=_NOW, batch_size=20)

    assert first["sent"] == 1
    assert second == {
        "inspected": 1,
        "candidates": 0,
        "sent": 0,
        "skipped": 1,
        "failed": 0,
        "failures": [],
    }
    assert len(bot_port.calls) == 1
    assert notifications.states[bot_port.calls[0]["message_id"]].state is (
        TodoBotTeamReviewNotificationState.SENT
    )


@pytest.mark.asyncio
async def test_skips_non_review_wait_and_unconfigured_nodes() -> None:
    bot_port = _BotPort()
    running = _service(
        todos=(_todo(status=TodoStatus.IN_PROGRESS),),
        runtime=_runtime(StatusEnum.RUNNING),
        bot_port=bot_port,
    )
    unconfigured = _service(
        todos=(_todo(),),
        revision=_revision(review_bot_id=None),
        bot_port=bot_port,
    )

    assert await running.execute_once(now=_NOW, batch_size=20) == {
        "inspected": 1,
        "candidates": 0,
        "sent": 0,
        "skipped": 1,
        "failed": 0,
        "failures": [],
    }
    assert await unconfigured.execute_once(now=_NOW, batch_size=20) == {
        "inspected": 1,
        "candidates": 0,
        "sent": 0,
        "skipped": 1,
        "failed": 0,
        "failures": [],
    }
    assert bot_port.calls == []


@pytest.mark.asyncio
async def test_bot_scope_failure_is_counted_without_raising() -> None:
    service = _service(todos=(_todo(),), available_bots=False)

    summary = await service.execute_once(now=_NOW, batch_size=20)

    assert summary["failed"] == 1
    assert summary["failures"] == ["todo_1"]
    assert summary["sent"] == 0


@pytest.mark.asyncio
async def test_transport_failure_is_counted_and_can_retry_next_tick() -> None:
    notifications = _Notifications()
    failed = _service(
        todos=(_todo(),),
        bot_port=_BotPort(fail=True),
        notifications=notifications,
    )
    recovered = _service(
        todos=(_todo(),),
        bot_port=_BotPort(),
        notifications=notifications,
    )

    first = await failed.execute_once(now=_NOW, batch_size=20)
    second = await recovered.execute_once(now=_NOW, batch_size=20)

    assert first["failed"] == 1
    assert first["failures"] == ["todo_1"]
    assert second["sent"] == 1
    assert len(notifications.claims) == 2


@pytest.mark.asyncio
async def test_unavailable_transport_is_a_fail_closed_no_op() -> None:
    service = UnavailableTodoBotTeamReviewNotifyService("transport unavailable")

    summary = await service.execute_once(now=_NOW, batch_size=20)

    assert summary == {
        "inspected": 0,
        "candidates": 0,
        "sent": 0,
        "skipped": 0,
        "failed": 0,
        "failures": [],
        "reason": "transport unavailable",
    }
