from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.todos.errors import (
    TodoCancelForbiddenError,
    TodoProductInvalidRuntimeBindingError,
    TodoProductRuntimeNotReadyError,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
    RolloutList,
    StageRolloutDetails,
)
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamDetail,
    BotTeamRecord,
    BotTeamRevisionRecord,
    BotTeamStatus,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    TodoProgressProjectionStepRecord,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteractionResponse,
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
)
from agentclaw.community.core.task.todos.services.todo_product_interaction_service import (
    TodoProductInteractionService,
)

NOW = datetime(2026, 11, 28, tzinfo=timezone.utc)
STEP_AT = "2026-11-28T01:02:03+00:00"


@dataclass
class _Repository:
    rows: dict[str, TodoProductInteraction]
    read_calls: list[dict[str, Any]] = field(default_factory=list)

    def _row(self, interaction_id: str) -> TodoProductInteraction:
        if interaction_id not in self.rows:
            raise KeyError(interaction_id)
        return self.rows[interaction_id]

    def _update(self, interaction_id: str, **changes: Any) -> TodoProductInteraction:
        row = self._row(interaction_id)
        result = TodoProductInteraction(**{**row.__dict__, **changes})
        self.rows[interaction_id] = result
        return result

    def create_interaction_single_flight(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        client_request_id: str,
        kind: TodoProductInteractionKind,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
        reply_to_interaction_id: str | None = None,
    ) -> TodoProductInteraction:
        existing = next(
            (
                row
                for row in self.rows.values()
                if row.todo_id == todo_id and row.client_request_id == client_request_id
            ),
            None,
        )
        if existing is not None:
            return existing
        row = TodoProductInteraction(
            interaction_id=interaction_id,
            client_request_id=client_request_id,
            todo_id=todo_id,
            kind=kind,
            actor_id=actor_id,
            actor_name=actor_name,
            request_message=message,
            delivery_state=TodoProductInteractionDeliveryState.SENDING,
            product_collet_id=product_collet_id,
            created_at=NOW.isoformat(),
            updated_at=NOW.isoformat(),
            target_interaction_id=reply_to_interaction_id,
        )
        self.rows[interaction_id] = row
        return row

    def get_or_create_system_interaction(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        kind: TodoProductInteractionKind,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        existing = self.rows.get(interaction_id)
        if existing is not None:
            return existing
        row = TodoProductInteraction(
            interaction_id=interaction_id,
            todo_id=todo_id,
            kind=kind,
            actor_id=actor_id,
            actor_name=actor_name,
            request_message=message,
            delivery_state=TodoProductInteractionDeliveryState.SENDING,
            product_collet_id=product_collet_id,
            created_at=NOW.isoformat(),
            updated_at=NOW.isoformat(),
        )
        self.rows[interaction_id] = row
        return row

    def request_cancel_and_create_stop(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        stop_interaction_id: str,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        self._update(
            interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
        )
        stop = TodoProductInteraction(
            interaction_id=stop_interaction_id,
            client_request_id=stop_interaction_id,
            todo_id=todo_id,
            kind=TodoProductInteractionKind.STOP_REQUEST,
            actor_id=actor_id,
            actor_name=actor_name,
            request_message=message,
            delivery_state=TodoProductInteractionDeliveryState.SENDING,
            product_collet_id=product_collet_id,
            created_at=NOW.isoformat(),
            updated_at=NOW.isoformat(),
            target_interaction_id=interaction_id,
        )
        self.rows[stop_interaction_id] = stop
        return stop

    def get_interaction(self, **kwargs: Any) -> TodoProductInteraction:
        return self._row(kwargs["interaction_id"])

    def list_interactions(
        self, *, todo_id: str, page: int, page_size: int
    ) -> tuple[TodoProductInteraction, ...]:
        self.read_calls.append(
            {
                "operation": "list_interactions",
                "todo_id": todo_id,
                "page": page,
                "page_size": page_size,
            }
        )
        rows = tuple(row for row in self.rows.values() if row.todo_id == todo_id)
        offset = (page - 1) * page_size
        return rows[offset : offset + page_size]

    def list_all_interactions(
        self, *, todo_id: str
    ) -> tuple[TodoProductInteraction, ...]:
        self.read_calls.append(
            {"operation": "list_all_interactions", "todo_id": todo_id}
        )
        return tuple(
            self.rows[key]
            for key in sorted(self.rows, key=lambda value: self.rows[value].created_at)
            if self.rows[key].todo_id == todo_id
        )

    def list_gate_failure_interactions(
        self, *, limit: int
    ) -> tuple[TodoProductInteraction, ...]:
        rows = tuple(
            row
            for row in self.rows.values()
            if row.kind is TodoProductInteractionKind.GATE_FAILURE
            and row.delivery_state is TodoProductInteractionDeliveryState.SENDING
            and row.attempt_count == 0
        )
        return rows[:limit]

    def get_blocking_interaction(self, *, todo_id: str):
        self.read_calls.append(
            {"operation": "get_blocking_interaction", "todo_id": todo_id}
        )
        return next(
            (
                row
                for row in self.rows.values()
                if row.todo_id == todo_id
                and row.kind is TodoProductInteractionKind.HUMAN_MESSAGE
                and row.delivery_state.value
                in {"sending", "delivery_unknown", "cancel_requested"}
            ),
            None,
        )

    def list_stale_interactions(self, *, now: Any, unclaimed_before: Any, limit: int):
        def parsed(value: str | None):
            return datetime.fromisoformat(value) if value else None

        return tuple(
            row
            for row in self.rows.values()
            if row.kind is not TodoProductInteractionKind.GATE_FAILURE
            and row.delivery_state.value
            in {"sending", "delivery_unknown", "cancel_requested"}
            and (
                (
                    parsed(row.delivery_deadline_at) is not None
                    and parsed(row.delivery_deadline_at) <= now
                )
                or (
                    row.delivery_deadline_at is None
                    and parsed(row.created_at) <= unclaimed_before
                )
            )
        )[:limit]

    def claim_interaction_execution(
        self, *, interaction_id: str, now: Any, delivery_deadline_at: Any
    ) -> TodoProductInteraction | None:
        row = self._row(interaction_id)
        if (
            row.delivery_state is not TodoProductInteractionDeliveryState.SENDING
            or row.attempt_count != 0
        ):
            return None
        return self._update(
            interaction_id,
            attempt_count=1,
            last_attempt_at=now.isoformat(),
            delivery_deadline_at=delivery_deadline_at.isoformat(),
            next_retry_at=None,
            failure_code=None,
        )

    def list_due_interactions(self, *, now: Any, limit: int):
        return tuple(
            row
            for row in self.rows.values()
            if row.delivery_state.value in {"sending", "delivery_unknown"}
            and (row.next_retry_at is None or row.next_retry_at <= now.isoformat())
        )[:limit]

    def begin_delivery_attempt(
        self,
        *,
        interaction_id: str,
        now: Any,
        delivery_deadline_at: Any,
        lease_until: Any,
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            attempt_count=self._row(interaction_id).attempt_count + 1,
            delivery_deadline_at=delivery_deadline_at.isoformat(),
            next_retry_at=lease_until.isoformat(),
            last_attempt_at=now.isoformat(),
        )

    def schedule_retry(
        self, *, interaction_id: str, failure_code: str, next_retry_at: Any
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            failure_code=failure_code,
            next_retry_at=next_retry_at.isoformat(),
        )

    def save_rollout_fence(
        self, *, interaction_id: str, collet_rollout_id: int, expected_revision: int
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            collet_rollout_id=collet_rollout_id,
            expected_revision=expected_revision,
        )

    def mark_delivery_unknown(
        self, *, interaction_id: str, failure_code: str
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            failure_code=failure_code,
        )

    def complete_interaction(
        self, *, interaction_id: str, response_type: str, response_message: str
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
            response=TodoProductInteractionResponse(
                type=response_type, message=response_message
            ),
            failure_code=None,
        )

    def fail_interaction(
        self,
        *,
        interaction_id: str,
        failure_code: str,
        response_type: str | None = None,
        response_message: str | None = None,
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.FAILED,
            failure_code=failure_code,
            response=(
                TodoProductInteractionResponse(response_type, response_message or "")
                if response_type is not None
                else None
            ),
        )

    def mark_cancelled(
        self, *, todo_id: str, interaction_id: str
    ) -> TodoProductInteraction:
        return self._update(
            interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.CANCELLED,
        )


class _RepositorySaveFailure(_Repository):
    def save_rollout_fence(
        self, *, interaction_id: str, collet_rollout_id: int, expected_revision: int
    ) -> TodoProductInteraction:
        raise RuntimeError("database write failed")


class _Todos:
    def __init__(self, stages: tuple[TodoStageRecord, ...] | None = None) -> None:
        self.todo = _todo()
        self.stages = stages or (_stage(),)

    def get_todo(self, **kwargs: Any) -> TodoRecord:
        return self.todo

    def get_todo_for_runtime(self, **kwargs: Any) -> TodoRecord:
        return self.todo

    def list_stages(self, **kwargs: Any) -> tuple[TodoStageRecord, ...]:
        return self.stages


class _BotTeams:
    def __init__(self) -> None:
        self.pinned_calls: list[dict[str, str]] = []

    def _revision(self) -> BotTeamRevisionRecord:
        return BotTeamRevisionRecord(
            bot_team_revision_id="todo_tplv_1",
            bot_team_id="todo_tpl_1",
            revision_no=1,
            name="Coding team",
            description="",
            nodes=(),
            definition_hash="a" * 64,
            created_by="human_1",
            published_by="human_1",
            published_at=NOW,
            created_at=NOW,
            updated_at=NOW,
            product_profile_id=55,
        )

    def get_bot_team(self, **kwargs: Any) -> BotTeamDetail:
        team = BotTeamRecord(
            bot_team_id="todo_tpl_1",
            space_id=7,
            name="Coding team",
            description="",
            status=BotTeamStatus.ACTIVE,
            published_revision_id="todo_tplv_1",
            created_by="human_1",
            updated_by="human_1",
            created_at=NOW,
            updated_at=NOW,
        )
        return BotTeamDetail(bot_team=team, revisions=(self._revision(),))

    def get_pinned_bot_team_revision(self, **kwargs: Any) -> BotTeamRevisionRecord:
        self.pinned_calls.append(dict(kwargs))
        return self._revision()


class _ProductProfiles:
    def __init__(
        self,
        *,
        result: InteractiveResult | None = None,
        query_failure: Exception | None = None,
        interactive_failure: Exception | None = None,
        rollouts: tuple[ColletRollout, ...] | None = None,
        rollouts_after_interactive: tuple[ColletRollout, ...] | None = None,
        multi_rollout_control: dict[str, Any] | None = None,
    ) -> None:
        self.result = result or InteractiveResult(type="RE_DO", message="已重新执行")
        self.query_failure = query_failure
        self.interactive_failure = interactive_failure
        self.rollouts = rollouts
        self.rollouts_after_interactive = rollouts_after_interactive
        self.multi_rollout_control = multi_rollout_control
        self.calls: list[dict[str, Any]] = []

    async def query_collet_rollout(self, collet_id: int, all_rollout: bool = True):
        self.calls.append({"op": "query", "collet_id": collet_id})
        if self.query_failure is not None:
            raise self.query_failure
        delivered = any(call["op"] == "interactive" for call in self.calls)
        selected = (
            self.rollouts_after_interactive
            if delivered and self.rollouts_after_interactive is not None
            else self.rollouts
        )
        values = list(selected or ())
        if not values:
            values = [_rollout()]
        return RolloutList(
            values,
            7,
            values[-1].rollout_id,
            False,
            multi_rollout_control=self.multi_rollout_control,
        )

    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ):
        self.calls.append(
            {
                "op": "query_stage_details",
                "stage_rollout_id": stage_rollout_id,
                "limit": limit,
            }
        )
        return StageRolloutDetails(
            stage_rollout_id=stage_rollout_id,
            session_id="session_1",
            messages=(
                {
                    "id": "m-1",
                    "role": "assistant",
                    "content": "runtime message",
                    "created_at": NOW.isoformat(),
                },
            ),
            bound=True,
            limit=limit,
            complete=True,
        )

    async def interactive(
        self,
        collet_rollout_id: int,
        interactive_uuid: str,
        interactive_context: str,
    ):
        self.calls.append(
            {
                "op": "interactive",
                "collet_rollout_id": collet_rollout_id,
                "interactive_uuid": interactive_uuid,
                "interactive_context": interactive_context,
            }
        )
        if self.interactive_failure is not None:
            raise self.interactive_failure
        return self.result


class _Projection:
    def __init__(
        self,
        steps_by_stage: (
            dict[int, tuple[TodoProgressProjectionStepRecord, ...]] | None
        ) = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.steps_by_stage = steps_by_stage

    def list_steps(self, *, todo_id: str, stage_rollout_id: int):
        self.calls.append(
            {
                "operation": "list_steps",
                "todo_id": todo_id,
                "stage_rollout_id": stage_rollout_id,
            }
        )
        if self.steps_by_stage is not None:
            return self.steps_by_stage.get(stage_rollout_id, ())
        return (
            TodoProgressProjectionStepRecord(
                progress_step_id=f"step_{stage_rollout_id}",
                todo_id=todo_id,
                stage_rollout_id=stage_rollout_id,
                stage_code="stage_1",
                status=TodoProgressStageStatus.COMPLETED,
                title="分析需求",
                detail="已完成需求梳理",
                occurred_at=STEP_AT,
                model_version="test",
                created_at=NOW,
                updated_at=NOW,
            ),
        )

    def list_steps_for_stage_rollouts(
        self, *, todo_id: str, stage_rollout_ids: tuple[int, ...]
    ) -> tuple[TodoProgressProjectionStepRecord, ...]:
        self.calls.append(
            {
                "operation": "list_steps_for_stage_rollouts",
                "todo_id": todo_id,
                "stage_rollout_ids": stage_rollout_ids,
            }
        )
        if self.steps_by_stage is not None:
            return tuple(
                row
                for stage_rollout_id in stage_rollout_ids
                for row in self.steps_by_stage.get(stage_rollout_id, ())
            )
        return tuple(
            TodoProgressProjectionStepRecord(
                progress_step_id=f"step_{stage_rollout_id}",
                todo_id=todo_id,
                stage_rollout_id=stage_rollout_id,
                stage_code="stage_1",
                status=TodoProgressStageStatus.COMPLETED,
                title="分析需求",
                detail="已完成需求梳理",
                occurred_at=STEP_AT,
                model_version="test",
                created_at=NOW,
                updated_at=NOW,
            )
            for stage_rollout_id in stage_rollout_ids
        )


class _Stages:
    def __init__(self, permission_error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.permission_calls: list[dict[str, Any]] = []
        self.permission_error = permission_error

    def require_cancel_permission(self, **kwargs: Any) -> TodoRecord:
        self.permission_calls.append(kwargs)
        if self.permission_error is not None:
            raise self.permission_error
        return _todo()

    def cancel(self, **kwargs: Any) -> TodoRecord:
        self.calls.append(kwargs)
        return _todo(status=TodoStatus.CANCELLED)


class _Recorder:
    def __init__(self, product: _ProductProfiles) -> None:
        self.repository = _Repository({})
        self.product = product


def _todo(status: TodoStatus = TodoStatus.IN_PROGRESS) -> TodoRecord:
    return TodoRecord(
        todo_id="todo_1",
        space_id=7,
        title="Implement feature",
        description="",
        bot_id="team_1",
        bot_name="Coding team",
        status=status,
        collab_context_id=None,
        created_by="human_1",
        created_at=NOW,
        updated_at=NOW,
        template_id="todo_tpl_1",
        template_version_id="todo_tplv_1",
        template_name_snapshot="Coding team",
        product_collet_id=22,
        owner_id="owner_1",
        owner_name="Owner One",
    )


def _stage_record(
    *,
    stage_instance_id: str,
    stage_key: str,
    stage_order_value: int,
    stage_name: str,
    purpose: str,
    status: TodoStageStatus,
    started_at: datetime,
    completed_at: datetime | None,
) -> TodoStageRecord:
    return TodoStageRecord(
        stage_instance_id=stage_instance_id,
        todo_id="todo_1",
        template_version_id="todo_tplv_1",
        stage_key=stage_key,
        stage_order=stage_order_value,
        collab_context_id=None,
        stage_name=stage_name,
        purpose=purpose,
        stage_kind="bot",
        executor_binding_key="bot",
        executor_subject_type="bot",
        executor_subject_id="bot_1",
        executor_subject_name="Bot One",
        owner_binding_key="owner",
        owner_user_id="owner_1",
        owner_user_name="Owner One",
        completion_gate_json="{}",
        status=status,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=started_at,
        completed_at=completed_at,
        created_at=NOW,
        updated_at=NOW,
    )


def _stage() -> TodoStageRecord:
    return _stage_record(
        stage_instance_id="todo_st_1",
        stage_key="stage_1",
        stage_order_value=1,
        stage_name="需求分析",
        purpose="分析需求",
        status=TodoStageStatus.IN_PROGRESS,
        started_at=NOW,
        completed_at=None,
    )


def _rollout(rollout_id: int = 501) -> ColletRollout:
    stage = StageRollout(
        name="stage_1",
        stage_rollout_id=rollout_id + 500,
        status=StatusEnum.RUNNING,
        assignee_type="bot",
        assignee_uuid="bot_1",
        input="input",
        session_id="session_1",
        artifacts=[
            Artifact(
                type="text",
                name="需求分析.md",
                content=ArtifactContentText("需求已完成"),
            )
        ],
        acceptances=[],
        error_msg="",
    )
    return ColletRollout(
        collet_id=22,
        rollout_id=rollout_id,
        stages=[stage],
        content="todo snapshot",
        status=StatusEnum.RUNNING,
    )


class _ArtifactQueries:
    async def list_artifacts(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
        include_history: bool = False,
    ) -> tuple[object, ...]:
        assert env is None
        assert include_history is True
        return ()


def _service(
    *,
    product: _ProductProfiles | None = None,
    repository: _Repository | None = None,
    stages: _Stages | None = None,
) -> tuple[
    TodoProductInteractionService,
    _Repository,
    _ProductProfiles,
    _Stages,
    _Projection,
]:
    recorder = _Recorder(product or _ProductProfiles())
    repository = repository or recorder.repository
    stages = stages or _Stages()
    projection = _Projection()
    return (
        TodoProductInteractionService(
            todos=_Todos(),
            bot_teams=_BotTeams(),
            product_profiles=recorder.product,
            repository=repository,
            stages=stages,
            projection=projection,
            artifact_queries=_ArtifactQueries(),
        ),
        repository,
        recorder.product,
        stages,
        projection,
    )


async def _drain_delivery_tasks(service: TodoProductInteractionService) -> None:
    while service._delivery_tasks:
        await asyncio.gather(*tuple(service._delivery_tasks))


def test_timeline_keeps_completed_stage_artifact_before_the_next_stage() -> None:
    stage_started = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
    stage_completed = datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)
    next_stage_started = datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)
    first = _stage_record(
        stage_instance_id="todo_st_1",
        stage_key="stage_1",
        stage_order_value=1,
        stage_name="需求分析",
        purpose="分析需求",
        status=TodoStageStatus.COMPLETED,
        started_at=stage_started,
        completed_at=stage_completed,
    )
    second = _stage_record(
        stage_instance_id="todo_st_2",
        stage_key="stage_2",
        stage_order_value=2,
        stage_name="代码开发",
        purpose="开发代码",
        status=TodoStageStatus.IN_PROGRESS,
        started_at=next_stage_started,
        completed_at=None,
    )
    first_runtime_stage = StageRollout(
        name="stage_1",
        stage_rollout_id=1001,
        status=StatusEnum.ACCEPTANCE_SUCCEED,
        assignee_type="bot",
        assignee_uuid="bot_1",
        input="input",
        session_id="session_1",
        artifacts=[
            Artifact(
                type="text",
                name="需求分析.md",
                content=ArtifactContentText("需求已完成"),
            )
        ],
        acceptances=[],
        error_msg="",
        created_at="2026-11-28T09:00:00+00:00",
        updated_at="2026-11-28T11:00:00+00:00",
    )
    second_runtime_stage = StageRollout(
        name="stage_2",
        stage_rollout_id=2002,
        status=StatusEnum.RUNNING,
        assignee_type="bot",
        assignee_uuid="bot_2",
        input="input",
        session_id="session_2",
        artifacts=[],
        acceptances=[],
        error_msg="",
        created_at="2026-11-28T09:00:00+00:00",
        updated_at="2026-11-28T11:00:00+00:00",
    )
    rollout = ColletRollout(
        collet_id=22,
        rollout_id=501,
        stages=[first_runtime_stage, second_runtime_stage],
        content="todo snapshot",
        status=StatusEnum.RUNNING,
    )
    projection = _Projection(
        steps_by_stage={
            1001: (
                TodoProgressProjectionStepRecord(
                    progress_step_id="step_1001",
                    todo_id="todo_1",
                    stage_rollout_id=1001,
                    stage_code="stage_1",
                    status=TodoProgressStageStatus.COMPLETED,
                    title="分析需求",
                    detail="已完成需求梳理",
                    occurred_at="2026-11-28T10:30:00+00:00",
                    model_version="test",
                    created_at=NOW,
                    updated_at=NOW,
                ),
            )
        }
    )
    product = _ProductProfiles(rollouts=(rollout,))
    service = TodoProductInteractionService(
        todos=_Todos(stages=(first, second)),
        bot_teams=_BotTeams(),
        product_profiles=product,
        repository=_Repository({}),
        stages=_Stages(),
        projection=projection,
        artifact_queries=_ArtifactQueries(),
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    assert [
        (event.event_type.value, event.stage_code) for event in result.timeline.events
    ] == [
        ("todo_started", None),
        ("stage_started", "stage_1"),
        ("progress", "stage_1"),
        ("artifact", "stage_1"),
        ("stage_started", "stage_2"),
    ]


def test_list_interactions_returns_timeline_without_raw_runtime_session() -> None:
    service, _repository, products, _stages, projection = _service()

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    assert result.items == ()
    assert [event.event_type.value for event in result.timeline.events] == [
        "todo_started",
        "stage_started",
        "progress",
        "artifact",
    ]
    assert [event.title for event in result.timeline.events] == [
        "待办开始",
        "阶段开始",
        "分析需求",
        "需求分析.md",
    ]
    assert products.calls == [{"op": "query", "collet_id": 22}]
    assert projection.calls == [
        {
            "operation": "list_steps_for_stage_rollouts",
            "todo_id": "todo_1",
            "stage_rollout_ids": (1001,),
        }
    ]


def test_timeline_reports_which_acceptance_gate_failed() -> None:
    runtime_stage = replace(
        StageRollout(
            name="stage_1",
            stage_rollout_id=1001,
            status=StatusEnum.ACCEPTANCE_FAILED,
            assignee_type="bot",
            assignee_uuid="bot_1",
            input="input",
            session_id="session_1",
            artifacts=[],
            acceptances=[],
            error_msg="",
            created_at="2026-11-28T10:00:00+00:00",
            updated_at="2026-11-28T11:00:00+00:00",
        ),
        acceptances=[
            AcceptanceResult(
                condition="单元测试全部通过",
                passed=False,
                reason="2 个用例失败：test_demo.py::test_case",
            )
        ],
    )
    rollout = replace(
        _rollout(), stages=[runtime_stage], status=StatusEnum.ACCEPTANCE_FAILED
    )
    product = _ProductProfiles(rollouts=(rollout,))
    service, _repository, _products, _stages, _projection = _service(product=product)

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    event = next(
        event for event in result.timeline.events if event.title == "门禁未通过"
    )
    assert event.event_type.value == "progress"
    assert event.stage_name == "需求分析"
    assert event.description == (
        "门禁未通过：\n- 单元测试全部通过：2 个用例失败：test_demo.py::test_case"
    )


def test_list_interactions_reuses_history_for_page_and_blocking_state() -> None:
    rows = {}
    for index, state in enumerate(
        (
            TodoProductInteractionDeliveryState.SUCCEEDED,
            TodoProductInteractionDeliveryState.SENDING,
            TodoProductInteractionDeliveryState.FAILED,
        ),
        start=1,
    ):
        interaction_id = f"tpi_{index}"
        rows[interaction_id] = TodoProductInteraction(
            interaction_id=interaction_id,
            client_request_id=interaction_id,
            todo_id="todo_1",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name="Human One",
            request_message=f"message {index}",
            delivery_state=state,
            product_collet_id=22,
            created_at=f"2026-11-28T0{index}:00:00+00:00",
            updated_at=f"2026-11-28T0{index}:00:01+00:00",
        )
    repository = _Repository(rows)
    service, _, _, _, _ = _service(repository=repository)

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=2, page_size=1
        )
    )

    assert [item.interaction_id for item in result.items] == ["tpi_2"]
    assert result.can_send is False
    assert result.blocking_interaction_id == "tpi_2"
    assert repository.read_calls == [
        {"operation": "list_all_interactions", "todo_id": "todo_1"}
    ]


def test_timeline_uses_rollout_local_stage_start_times() -> None:
    first_rollout = _rollout(501)
    first_rollout = replace(
        first_rollout,
        stages=[
            replace(
                first_rollout.stages[0],
                created_at="2026-11-28T10:00:00+00:00",
                updated_at="2026-11-28T10:00:00+00:00",
            )
        ],
    )
    second_rollout = _rollout(502)
    second_rollout = replace(
        second_rollout,
        stages=[
            replace(
                second_rollout.stages[0],
                created_at="2026-11-28T11:00:00+00:00",
                updated_at="2026-11-28T11:00:00+00:00",
            )
        ],
    )
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(rollouts=(first_rollout, second_rollout)),
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    stage_times = {
        event.rollout_id: event.occurred_at
        for event in result.timeline.events
        if event.event_type.value == "stage_started"
    }
    assert stage_times == {
        501: "2026-11-28T10:00:00+00:00",
        502: "2026-11-28T11:00:00+00:00",
    }


def test_timeline_sessions_group_events_by_product_rollout_versions() -> None:
    interaction = TodoProductInteraction(
        interaction_id="tpi_10",
        client_request_id="tpi_10",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name="Human One",
        request_message="请重新执行",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=22,
        created_at="2026-11-28T11:00:00+00:00",
        updated_at="2026-11-28T11:00:01+00:00",
        collet_rollout_id=501,
        expected_revision=7,
        response=TodoProductInteractionResponse("RE_DO", "已重新执行"),
    )
    repository = _Repository({"tpi_10": interaction})
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(
            rollouts=(_rollout(501), _rollout(502)),
        ),
        repository=repository,
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    assert [session.speaker.value for session in result.timeline.sessions] == [
        "todo_assistant",
        "human",
    ]
    default_session = result.timeline.sessions[0]
    human_session = result.timeline.sessions[1]
    assert default_session.event_ids == (
        "timeline_todo_todo_1",
        "timeline_stage_501_1001",
        "timeline_progress_step_1001",
        "timeline_artifact_501_1001_1",
    )
    assert human_session.event_ids == (
        "timeline_stage_502_1002",
        "timeline_progress_step_1002",
        "timeline_artifact_502_1002_1",
    )
    assert human_session.interaction_ids == ("tpi_10",)
    assert "timeline_artifact_501_1001_1" not in human_session.event_ids


def test_each_human_interaction_starts_an_independent_display_session() -> None:
    first = TodoProductInteraction(
        interaction_id="tpi_10",
        client_request_id="tpi_10",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name="Human One",
        request_message="请重新执行",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=22,
        created_at="2026-11-28T11:00:00+00:00",
        updated_at="2026-11-28T11:00:01+00:00",
        collet_rollout_id=501,
        expected_revision=7,
        response=TodoProductInteractionResponse("RE_DO", "已重新执行"),
    )
    second = TodoProductInteraction(
        interaction_id="tpi_11",
        client_request_id="tpi_11",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name="Human One",
        request_message="再补充价格变化",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=22,
        created_at="2026-11-28T12:00:00+00:00",
        updated_at="2026-11-28T12:00:01+00:00",
        collet_rollout_id=502,
        expected_revision=8,
        target_interaction_id="tpi_10",
        response=TodoProductInteractionResponse("RE_DO", "已再次执行"),
    )
    third = TodoProductInteraction(
        interaction_id="tpi_12",
        client_request_id="tpi_12",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name="Human One",
        request_message="不用回复，我测试下",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=22,
        created_at="2026-11-28T13:00:00+00:00",
        updated_at="2026-11-28T13:00:01+00:00",
        collet_rollout_id=503,
        expected_revision=9,
        target_interaction_id="tpi_11",
        response=TodoProductInteractionResponse("DO_NOTHING", "不用调整方案"),
    )
    outer = TodoProductInteraction(
        interaction_id="tpi_20",
        client_request_id="tpi_20",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name="Human One",
        request_message="开启另一项分析",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=22,
        created_at="2026-11-28T14:00:00+00:00",
        updated_at="2026-11-28T14:00:01+00:00",
        collet_rollout_id=503,
        expected_revision=9,
        response=TodoProductInteractionResponse("RE_DO", "已开启另一项分析"),
    )
    repository = _Repository(
        {
            "tpi_10": first,
            "tpi_11": second,
            "tpi_12": third,
            "tpi_20": outer,
        }
    )
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(
            rollouts=(
                _rollout(501),
                _rollout(502),
                _rollout(503),
                _rollout(504),
            ),
        ),
        repository=repository,
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    human_sessions = result.timeline.sessions[1:]
    assert [session.interaction_ids for session in human_sessions] == [
        ("tpi_10",),
        ("tpi_11",),
        ("tpi_12",),
        ("tpi_20",),
    ]
    assert set(human_sessions[0].event_ids) == {
        "timeline_stage_502_1002",
        "timeline_progress_step_1002",
        "timeline_artifact_502_1002_1",
    }
    assert set(human_sessions[1].event_ids) == {
        "timeline_stage_503_1003",
        "timeline_progress_step_1003",
        "timeline_artifact_503_1003_1",
    }
    assert human_sessions[2].event_ids == ()
    assert set(human_sessions[3].event_ids) == {
        "timeline_stage_504_1004",
        "timeline_progress_step_1004",
        "timeline_artifact_504_1004_1",
    }
    trigger_by_rollout = {
        event.rollout_id: event.trigger_interaction_id
        for event in result.timeline.events
        if event.rollout_id is not None
    }
    assert trigger_by_rollout == {
        501: None,
        502: "tpi_10",
        503: "tpi_11",
        504: "tpi_20",
    }


def test_list_timeline_keeps_local_history_when_runtime_is_unavailable() -> None:
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(query_failure=RuntimeError("runtime unavailable")),
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    assert result.timeline.error_code == "product_timeline_unavailable"
    assert [event.event_type.value for event in result.timeline.events] == [
        "todo_started",
        "stage_started",
    ]


def test_send_returns_sending_then_background_writes_success() -> None:
    async def scenario() -> None:
        service, repository, products, _stages, _projection = _service()

        created = await service.send_interaction(
            todo_id="todo_1",
            actor_id="human_1",
            actor_name="Human One",
            client_request_id="client-request-send",
            message="请重新执行",
        )
        assert created.delivery_state is TodoProductInteractionDeliveryState.SENDING

        await _drain_delivery_tasks(service)
        result = repository.rows[created.interaction_id]
        assert result.delivery_state is TodoProductInteractionDeliveryState.SUCCEEDED
        assert result.response is not None
        assert result.response.type == "RE_DO"
        assert products.calls[-1]["collet_rollout_id"] == 501
        assert products.calls[-1]["interactive_uuid"] == created.interaction_id
        assert products.calls[-1]["interactive_context"] == "请重新执行"
        assert result.expected_revision == 7
        assert result.attempt_count == 1
        assert result.actor_name == "Human One"

    asyncio.run(scenario())


def test_idempotent_send_calls_interactive_once() -> None:
    async def scenario() -> None:
        service, repository, products, _stages, _projection = _service()
        request = dict(
            todo_id="todo_1",
            actor_id="human_1",
            actor_name="Human One",
            client_request_id="client-request-idempotent",
            message="请重新执行",
        )

        first, second = await asyncio.gather(
            service.send_interaction(**request),
            service.send_interaction(**request),
        )
        await _drain_delivery_tasks(service)

        assert first.interaction_id == second.interaction_id
        assert repository.rows[first.interaction_id].attempt_count == 1
        assert (
            len([call for call in products.calls if call["op"] == "interactive"]) == 1
        )

    asyncio.run(scenario())


def test_version_conflict_is_failed_not_replayed() -> None:
    async def scenario() -> None:
        service, repository, products, _stages, _projection = _service(
            product=_ProductProfiles(
                interactive_failure=ContextCollabVersionConflict("stale")
            )
        )
        created = await service.send_interaction(
            todo_id="todo_1",
            actor_id="human_1",
            actor_name="Human One",
            client_request_id="client-request-conflict",
            message="请重新执行",
        )
        await _drain_delivery_tasks(service)

        result = repository.rows[created.interaction_id]
        assert result.delivery_state is TodoProductInteractionDeliveryState.FAILED
        assert result.failure_code == "stale_rollout_revision"
        assert (
            len([call for call in products.calls if call["op"] == "interactive"]) == 1
        )

    asyncio.run(scenario())


def test_explicit_timeout_is_terminal_and_not_retried() -> None:
    async def scenario() -> None:
        service, repository, products, _stages, _projection = _service(
            product=_ProductProfiles(interactive_failure=TimeoutError("timeout"))
        )
        created = await service.send_interaction(
            todo_id="todo_1",
            actor_id="human_1",
            actor_name="Human One",
            client_request_id="client-request-timeout",
            message="请重新执行",
        )
        await _drain_delivery_tasks(service)

        result = repository.rows[created.interaction_id]
        assert result.delivery_state is TodoProductInteractionDeliveryState.FAILED
        assert result.failure_code == "interaction_delivery_unknown"
        assert (
            len([call for call in products.calls if call["op"] == "interactive"]) == 1
        )

    asyncio.run(scenario())


def test_different_todos_execute_interactions_concurrently() -> None:
    class ConcurrentProfiles(_ProductProfiles):
        def __init__(self) -> None:
            super().__init__()
            self.active = 0
            self.max_active = 0
            self.both_started = asyncio.Event()
            self.release = asyncio.Event()

        async def interactive(
            self,
            collet_rollout_id: int,
            interactive_uuid: str,
            interactive_context: str,
        ):
            self.calls.append(
                {
                    "op": "interactive",
                    "collet_rollout_id": collet_rollout_id,
                    "interactive_uuid": interactive_uuid,
                    "interactive_context": interactive_context,
                }
            )
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.active == 2:
                self.both_started.set()
            await self.release.wait()
            self.active -= 1
            return self.result

    async def scenario() -> None:
        products = ConcurrentProfiles()
        service, _repository, _products, _stages, _projection = _service(
            product=products
        )
        await service.send_interaction(
            todo_id="todo_1",
            actor_id="human_1",
            actor_name="Human One",
            client_request_id="client-request-concurrent-1",
            message="任务一",
        )
        await service.send_interaction(
            todo_id="todo_2",
            actor_id="human_2",
            actor_name="Human Two",
            client_request_id="client-request-concurrent-2",
            message="任务二",
        )
        await asyncio.wait_for(products.both_started.wait(), timeout=1)
        assert products.max_active == 2
        products.release.set()
        await _drain_delivery_tasks(service)

    asyncio.run(scenario())


def test_watchdog_fails_stale_interaction_without_calling_product() -> None:
    async def scenario() -> None:
        service, repository, products, _stages, _projection = _service()
        row = repository.create_interaction_single_flight(
            todo_id="todo_1",
            interaction_id="tpi_stale",
            client_request_id="tpi_stale",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="请重新执行",
            product_collet_id=22,
        )
        repository._update(
            row.interaction_id,
            created_at=(NOW - timedelta(minutes=7)).isoformat(),
        )

        summary = await service.expire_stale_interactions(now=NOW, batch_size=10)

        assert summary == {
            "stale": 1,
            "failed": 1,
            "failed_interactions": ("tpi_stale",),
        }
        assert repository.rows[row.interaction_id].delivery_state is (
            TodoProductInteractionDeliveryState.FAILED
        )
        assert not [call for call in products.calls if call["op"] == "interactive"]

    asyncio.run(scenario())


def test_watchdog_fails_stale_cancel_requested_interaction() -> None:
    async def scenario() -> None:
        service, repository, _products, _stages, _projection = _service()
        row = repository.create_interaction_single_flight(
            todo_id="todo_1",
            interaction_id="tpi_cancel_stale",
            client_request_id="tpi_cancel_stale",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="请重新执行",
            product_collet_id=22,
        )
        repository._update(
            row.interaction_id,
            delivery_state=TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
            delivery_deadline_at=(NOW - timedelta(minutes=1)).isoformat(),
        )

        summary = await service.expire_stale_interactions(now=NOW, batch_size=10)

        assert summary["failed_interactions"] == (row.interaction_id,)
        assert repository.rows[row.interaction_id].delivery_state is (
            TodoProductInteractionDeliveryState.FAILED
        )

    asyncio.run(scenario())


def test_watchdog_leaves_fresh_sending_interaction_untouched() -> None:
    async def scenario() -> None:
        service, repository, _products, _stages, _projection = _service()
        row = repository.create_interaction_single_flight(
            todo_id="todo_1",
            interaction_id="tpi_fresh",
            client_request_id="tpi_fresh",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="请重新执行",
            product_collet_id=22,
        )

        summary = await service.expire_stale_interactions(now=NOW, batch_size=10)

        assert summary == {"stale": 0, "failed": 0, "failed_interactions": ()}
        assert repository.rows[row.interaction_id].delivery_state is (
            TodoProductInteractionDeliveryState.SENDING
        )

    asyncio.run(scenario())


def test_cancel_only_projects_cancelled_after_protocol_shutdown() -> None:
    async def scenario() -> None:
        products = _ProductProfiles(
            result=InteractiveResult(type="SHUTDOWN", message="已停止")
        )
        service, repository, _products, stages, _projection = _service(product=products)
        repository.create_interaction_single_flight(
            todo_id="todo_1",
            interaction_id="int_1",
            client_request_id="int_1",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="请继续",
            product_collet_id=22,
        )

        stop = await service.cancel_interaction(
            todo_id="todo_1",
            actor_id="owner_1",
            actor_name="Owner One",
            interaction_id="int_1",
        )
        assert stop.delivery_state is TodoProductInteractionDeliveryState.SENDING
        await _drain_delivery_tasks(service)

        assert repository.rows[stop.interaction_id].delivery_state is (
            TodoProductInteractionDeliveryState.SUCCEEDED
        )
        assert repository.rows["int_1"].delivery_state is (
            TodoProductInteractionDeliveryState.CANCELLED
        )
        assert stages.permission_calls == [{"todo_id": "todo_1", "actor_id": "owner_1"}]
        assert stages.calls[0]["todo_id"] == "todo_1"

    asyncio.run(scenario())


def test_cancel_stop_message_is_delivered_verbatim_to_the_product_runtime() -> None:
    """``_deliver`` forwards the queued STOP_REQUEST message unchanged.

    The cancellation service queues the explicit-stop consent command as the
    STOP_REQUEST ``request_message``; ``_deliver`` must pass exactly that text
    to ``interactive`` — not a paraphrase and not a bare protocol object — so
    the runtime's consent grammar sees a command that actually satisfies it
    (CDO 2026-12-16).
    """
    from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
        EXPLICIT_STOP_COMMAND,
        is_explicit_shutdown_request,
    )

    async def scenario() -> None:
        products = _ProductProfiles(
            result=InteractiveResult(type="SHUTDOWN", message="已停止")
        )
        service, repository, _products, _stages, _projection = _service(
            product=products
        )
        repository.create_interaction_single_flight(
            todo_id="todo_1",
            interaction_id="int_1",
            client_request_id="int_1",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="请继续",
            product_collet_id=22,
        )
        stop = await service.cancel_interaction(
            todo_id="todo_1",
            actor_id="owner_1",
            actor_name="Owner One",
            interaction_id="int_1",
        )
        assert stop.kind is TodoProductInteractionKind.STOP_REQUEST
        assert stop.request_message == EXPLICIT_STOP_COMMAND
        assert is_explicit_shutdown_request(stop.request_message)
        await _drain_delivery_tasks(service)

        interactive_calls = [
            call for call in products.calls if call["op"] == "interactive"
        ]
        assert len(interactive_calls) == 1
        assert interactive_calls[0]["interactive_uuid"] == stop.interaction_id
        assert (
            interactive_calls[0]["interactive_context"]
            == repository.rows[stop.interaction_id].request_message
        )
        assert interactive_calls[0]["interactive_context"] == EXPLICIT_STOP_COMMAND

    asyncio.run(scenario())


def test_cancel_rejects_unauthorized_actor_before_creating_or_delivering_stop() -> None:
    async def scenario() -> None:
        products = _ProductProfiles(
            result=InteractiveResult(type="SHUTDOWN", message="已停止")
        )
        stages = _Stages(
            permission_error=TodoCancelForbiddenError(
                "Todo cancellation requires its owner or a Space admin"
            )
        )
        service, repository, _products, _stages, _projection = _service(
            product=products, stages=stages
        )
        repository.create_interaction_single_flight(
            todo_id="todo_1",
            interaction_id="int_1",
            client_request_id="int_1",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="请继续",
            product_collet_id=22,
        )

        with pytest.raises(TodoCancelForbiddenError):
            await service.cancel_interaction(
                todo_id="todo_1",
                actor_id="human_1",
                actor_name="Human One",
                interaction_id="int_1",
            )

        assert stages.permission_calls == [{"todo_id": "todo_1", "actor_id": "human_1"}]
        assert set(repository.rows) == {"int_1"}
        assert repository.rows["int_1"].delivery_state is (
            TodoProductInteractionDeliveryState.SENDING
        )
        assert products.calls == []
        assert service._delivery_tasks == set()

    asyncio.run(scenario())


def test_local_rollout_fence_write_failure_becomes_terminal_failure() -> None:
    async def scenario() -> None:
        repository = _RepositorySaveFailure({})
        service, _repository, _products, _stages, _projection = _service(
            repository=repository
        )
        created = await service.send_interaction(
            todo_id="todo_1",
            actor_id="human_1",
            actor_name="Human One",
            client_request_id="client-request-fence-failure",
            message="请重新执行",
        )
        await _drain_delivery_tasks(service)

        assert repository.rows[created.interaction_id].delivery_state is (
            TodoProductInteractionDeliveryState.FAILED
        )

    asyncio.run(scenario())


def test_pending_runtime_service_errors_construct_bare() -> None:
    """The Todo runtime guards raise DomainErrors, not ``__init__`` TypeErrors.

    ``DomainError.__init__`` demands ``detail`` positionally. Both runtime
    guard errors used to be raised bare at every call site, so a Todo whose
    Product runtime was still provisioning failed with a 500 TypeError at the
    server instead of the published 409 (online 2026-12-02,
    GET .../todos/{todo_id}/product-interactions).
    """
    not_ready = TodoProductRuntimeNotReadyError()
    assert not_ready.detail == "Todo product runtime is not ready"
    assert str(not_ready) == "Todo product runtime is not ready"

    invalid_binding = TodoProductInvalidRuntimeBindingError()
    assert invalid_binding.detail == "Todo runtime binding is invalid"
    assert str(invalid_binding) == "Todo runtime binding is invalid"


def test_list_interactions_pending_runtime_raises_conflict_not_500() -> None:
    todos = _Todos()
    todos.todo = replace(
        _todo(),
        product_collet_id=None,
        collab_context_id=None,
    )
    service = TodoProductInteractionService(
        todos=todos,
        bot_teams=_BotTeams(),
        product_profiles=_ProductProfiles(),
        repository=_Repository({}),
        stages=_Stages(),
        projection=_Projection(),
        artifact_queries=_ArtifactQueries(),
    )

    with pytest.raises(TodoProductRuntimeNotReadyError) as raised:
        asyncio.run(
            service.list_interactions(
                todo_id="todo_1", actor_id="human_1", page=1, page_size=20
            )
        )

    assert raised.value.detail == "Todo product runtime is not ready"


def test_gate_failure_creates_assistant_interaction_and_new_rollout() -> None:
    original = _rollout(501)
    source = replace(
        original,
        stages=[replace(original.stages[0], status=StatusEnum.ACCEPTANCE_FAILED)],
        status=StatusEnum.ACCEPTANCE_FAILED,
    )
    target = _rollout(502)
    products = _ProductProfiles(
        rollouts=(source,),
        rollouts_after_interactive=(source, target),
        result=InteractiveResult(type="OPTIMIZE", message="修复缺陷并重新执行"),
    )
    service, repository, _products, _stages, _projection = _service(product=products)

    async def scenario() -> TodoProductInteractionDeliveryState:
        return await service.submit_gate_failure(
            todo_id="todo_1",
            actor_id="owner_1",
            stage_rollout_id=1001,
            feedback="stage_1门禁未通过：测试失败",
        )

    submitted = asyncio.run(scenario())
    assert submitted is TodoProductInteractionDeliveryState.SENDING
    interaction = repository.rows["gate_failure:todo_1:1001"]
    assert interaction.actor_name == "待办助手"
    assert interaction.delivery_state is TodoProductInteractionDeliveryState.SENDING
    assert [call["op"] for call in products.calls] == []

    summary = asyncio.run(
        service.process_gate_failures(
            now=NOW,
            batch_size=10,
        )
    )
    assert summary == {
        "inspected": 1,
        "claimed": 1,
        "succeeded": 1,
        "failed": 0,
        "failed_interactions": (),
    }
    completed = repository.rows["gate_failure:todo_1:1001"]
    assert completed.delivery_state is TodoProductInteractionDeliveryState.SUCCEEDED
    assert [call["op"] for call in products.calls] == [
        "query",
        "interactive",
        "query",
    ]

    submitted_again = asyncio.run(scenario())
    assert submitted_again is TodoProductInteractionDeliveryState.SUCCEEDED
    assert summary["succeeded"] == 1
    assert [call["op"] for call in products.calls].count("interactive") == 1


def test_gate_failure_submit_skips_human_space_membership() -> None:
    """Automatic gate submission must not use Human Space-membership views."""

    class _MembershipDeniedTodos(_Todos):
        def get_todo(self, **kwargs: Any) -> TodoRecord:
            raise AssertionError("submit_gate_failure must not use get_todo")

    class _MembershipDeniedBotTeams(_BotTeams):
        def get_bot_team(self, **kwargs: Any) -> BotTeamDetail:
            raise AssertionError(
                "submit_gate_failure must not use the Human Bot-team view"
            )

    recorder = _Recorder(_ProductProfiles())
    service = TodoProductInteractionService(
        todos=_MembershipDeniedTodos(),
        bot_teams=_MembershipDeniedBotTeams(),
        product_profiles=recorder.product,
        repository=recorder.repository,
        stages=_Stages(),
        projection=_Projection(),
        artifact_queries=_ArtifactQueries(),
    )

    async def scenario() -> TodoProductInteractionDeliveryState:
        return await service.submit_gate_failure(
            todo_id="todo_1",
            actor_id="owner_1",
            stage_rollout_id=1001,
            feedback="stage_1门禁未通过：测试失败",
        )

    assert asyncio.run(scenario()) is TodoProductInteractionDeliveryState.SENDING
    assert service._bot_teams.pinned_calls == [
        {
            "bot_team_id": "todo_tpl_1",
            "bot_team_revision_id": "todo_tplv_1",
        }
    ]
    interaction = recorder.repository.rows["gate_failure:todo_1:1001"]
    assert interaction.actor_id == "owner_1"
    assert interaction.actor_name == "待办助手"


def test_gate_failure_requires_replan_and_new_rollout() -> None:
    original = _rollout(501)
    source = replace(
        original,
        stages=[replace(original.stages[0], status=StatusEnum.ACCEPTANCE_FAILED)],
        status=StatusEnum.ACCEPTANCE_FAILED,
    )
    service, repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(
            rollouts=(source,),
            result=InteractiveResult(type="DO_NOTHING", message="保持原方案"),
        )
    )

    async def submit() -> TodoProductInteractionDeliveryState:
        return await service.submit_gate_failure(
            todo_id="todo_1",
            actor_id="owner_1",
            stage_rollout_id=1001,
            feedback="stage_1门禁未通过：测试失败",
        )

    async def process() -> dict[str, object]:
        return await service.process_gate_failures(now=NOW, batch_size=10)

    assert asyncio.run(submit()) is TodoProductInteractionDeliveryState.SENDING
    summary = asyncio.run(process())
    assert summary["failed"] == 1
    assert summary["failed_interactions"] == ("gate_failure:todo_1:1001",)
    assert repository.rows["gate_failure:todo_1:1001"].failure_code == (
        "gate_failure_not_replanned"
    )
    assert repository.rows["gate_failure:todo_1:1001"].response == (
        TodoProductInteractionResponse(type="DO_NOTHING", message="保持原方案")
    )


def test_clarification_facts_project_to_paired_timeline_events():
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
        ClarificationRecord,
        SessionRoute,
    )
    from agentclaw.community.core.task.todos.services.todo_product_interaction_timeline import (
        _clarification_events,
    )

    events = _clarification_events(
        "todo-1",
        (
            ClarificationRecord(
                event_ref="evt_0123456789abcdef0123456789abcdef",
                stage_rollout_id=101,
                todo_id="todo-1",
                question="是否包含历史数据？",
                context="需求澄清阶段",
                route=SessionRoute("l1", "session-1", "bot-1", "owner-1", "", "run-1"),
                result="confirmed",
                conclusion="包含最近三个月数据",
                participants=("149844",),
                confirmed_at="2026-12-09T10:00:00+08:00",
                closed=True,
                required_at="2026-12-09T01:00:00+00:00",
                result_at="2026-12-09T02:00:00+00:00",
            ),
        ),
        {101: ("clarification", "需求澄清", 7)},
    )

    assert [event.event_type.value for event in events] == [
        "clarification_required",
        "clarification_result",
    ]
    assert events[0].clarification_question == "是否包含历史数据？"
    assert events[0].clarification_ref == events[1].clarification_ref
    assert events[1].clarification_conclusion == "包含最近三个月数据"
    assert events[1].clarification_participants == ("149844",)
