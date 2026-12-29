from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import pytest

from agentclaw.community.core.spaces.errors import SpaceAccessDeniedError
from agentclaw.community.core.spaces.models import SpaceRole
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
    RolloutList,
)
from agentclaw.community.core.task.todos.errors import TodoStateConflictError
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.services.todo_stage_service import (
    TodoStageService,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    build_todo_stop_request_id,
)

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


def _todo(**overrides: Any) -> TodoRecord:
    values: dict[str, Any] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Implement feature",
        "description": "Review output",
        "bot_id": "bot_team_1",
        "bot_name": "Coding team",
        "status": TodoStatus.PENDING_ACTION,
        "collab_context_id": None,
        "created_by": "owner_1",
        "created_at": NOW,
        "updated_at": NOW,
        "template_id": "todo_tpl_1",
        "template_version_id": "todo_tplv_1",
        "current_stage_instance_id": "bot_stage",
        "product_collet_id": 22,
    }
    values.update(overrides)
    return TodoRecord(**values)


def _stage(**overrides: Any) -> TodoStageRecord:
    values: dict[str, Any] = {
        "stage_instance_id": "approval_stage",
        "todo_id": "todo_1",
        "template_version_id": "todo_tplv_1",
        "stage_key": "stage_1__approval",
        "stage_order": 2,
        "stage_name": "代码开发审批",
        "purpose": "确认代码开发结果",
        "stage_kind": "human",
        "executor_binding_key": "owner",
        "executor_subject_type": "human",
        "executor_subject_id": "owner_1",
        "executor_subject_name": "Owner One",
        "owner_binding_key": "owner",
        "owner_user_id": "owner_1",
        "owner_user_name": "Owner One",
        "completion_gate_json": "{}",
        "status": TodoStageStatus.NOT_STARTED,
        "collab_context_id": None,
        "pending_action_kind": None,
        "state_reason": None,
        "requested_action": None,
        "started_at": None,
        "completed_at": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return TodoStageRecord(**values)


class _Todos:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo
        self.stage = _stage()
        self.outcome_calls: list[dict[str, Any]] = []
        self.cancel_calls: list[dict[str, Any]] = []

    def get_todo(self, **_: Any) -> TodoRecord:
        return self.todo

    def list_stages(self, **_: Any) -> tuple[TodoStageRecord, ...]:
        return (self.stage,)

    def apply_stage_outcome(self, **outcome: Any) -> TodoRecord:
        self.outcome_calls.append(outcome)
        return self.todo

    def cancel_todo(self, **kwargs: Any) -> TodoRecord:
        self.cancel_calls.append(kwargs)
        return self.todo


class _Spaces:
    def require_space_member(self, *, space_id: int, user_id: str, **_: Any) -> None:
        if space_id != 7 or user_id not in {"owner_1", "member_1"}:
            raise SpaceAccessDeniedError("space membership required")

    def get_space_role(self, **_: Any) -> SpaceRole:
        return SpaceRole.MEMBER


class _Progress:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def report_internal(self, event: ProgressEvent, request_id: str) -> dict:
        self.calls.append(
            {
                "op": "report_internal",
                "event": event.to_dict(),
                "request_id": request_id,
            }
        )
        return {"accepted": True, "type": event.type.value, "revision": 5}


class _Products:
    def __init__(
        self,
        status: StatusEnum = StatusEnum.RUN_FINISHED,
        *,
        stopped: bool = False,
        interaction_type: AdjustTypeEnum = AdjustTypeEnum.SHUTDOWN,
        dsl: bool = False,
        missing_rollout: bool = False,
    ) -> None:
        self.status = status
        self.stopped = stopped
        self.dsl = dsl
        self.missing_rollout = missing_rollout
        self.interaction_type = interaction_type
        self.calls: list[dict[str, Any]] = []

    async def interactive(
        self,
        collet_rollout_id: int,
        interactive_uuid: str,
        interactive_context: str,
    ) -> InteractiveResult:
        self.calls.append(
            {
                "op": "interactive",
                "collet_rollout_id": collet_rollout_id,
                "interactive_uuid": interactive_uuid,
                "interactive_context": interactive_context,
            }
        )
        return InteractiveResult(self.interaction_type, "已停止")

    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> list[ColletRollout]:
        self.calls.append(
            {
                "op": "query_collet_rollout",
                "collet_id": collet_id,
                "all_rollout": all_rollout,
            }
        )
        if self.missing_rollout:
            return RolloutList([], 4, None, self.stopped)
        if self.dsl:
            return RolloutList(
                [
                    ColletRollout(
                        22,
                        601,
                        [
                            StageRollout(
                                "stage_1",
                                1001,
                                StatusEnum.RUNNING,
                                "bot",
                                "bot_1",
                                "todo snapshot",
                                "session_1",
                                [],
                                [],
                                "",
                            )
                        ],
                        '{"id": 601, "status": "RUNNING"}',
                        StatusEnum.RUNNING,
                    )
                ],
                4,
                None,
                self.stopped,
                execution_engine="collaboration_dsl_v1",
            )

        return RolloutList(
            [
                ColletRollout(
                    22,
                    501,
                    [
                        StageRollout(
                            "stage_1",
                            1001,
                            self.status,
                            "bot",
                            "bot_1",
                            "Implement",
                            "session_1",
                            [],
                            [],
                            "",
                        )
                    ],
                    "todo snapshot",
                    self.status,
                )
            ],
            4,
            501,
            self.stopped,
        )


class _Cancellations:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.requests: list[dict[str, object]] = []

    async def submit_stop_request(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        self.requests.append(
            {
                "todo_id": todo_id,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "product_collet_id": product_collet_id,
            }
        )
        if self.fail:
            raise TodoStateConflictError("stop queue unavailable")
        return TodoProductInteraction(
            interaction_id=build_todo_stop_request_id(todo_id),
            client_request_id=build_todo_stop_request_id(todo_id),
            todo_id=todo_id,
            kind=TodoProductInteractionKind.STOP_REQUEST,
            actor_id=actor_id,
            actor_name=actor_name,
            request_message=EXPLICIT_STOP_COMMAND,
            delivery_state=TodoProductInteractionDeliveryState.SENDING,
            product_collet_id=product_collet_id,
            created_at=NOW.isoformat(),
            updated_at=NOW.isoformat(),
        )


def _service(
    todo: TodoRecord,
    products: _Products,
    *,
    progress: _Progress | None = None,
    cancellations: _Cancellations | None = None,
) -> tuple[TodoStageService, _Todos, _Products, _Progress]:
    todos = _Todos(todo)
    progress = progress or _Progress()
    return (
        TodoStageService(
            repository=todos,
            space_access=_Spaces(),
            product_profiles=products,
            rollout_progress=progress,
            cancellations=cancellations or _Cancellations(),
        ),
        todos,
        products,
        progress,
    )


@pytest.mark.parametrize("actor_id", ["owner_1", "member_1"])
def test_hidden_manual_review_reports_acceptance_to_protocol_event(
    actor_id: str,
) -> None:
    products = _Products()
    service, todos, _products, progress = _service(
        _todo(product_collet_id=22, owner_id="owner_1"), products
    )

    result = asyncio.run(
        service.complete_human_stage(
            todo_id="todo_1",
            stage_instance_id="approval_stage",
            actor_id=actor_id,
            summary="人工审核通过",
            idempotency_key="review-pass-1",
            result={"approved": True},
        )
    )

    assert result.todo_id == "todo_1"
    # The hidden Human action must not mutate the local visible Bot pointer.
    assert result.current_stage_instance_id == "bot_stage"
    assert products.calls == [
        {
            "op": "query_collet_rollout",
            "collet_id": 22,
            "all_rollout": False,
        }
    ]
    assert todos.outcome_calls == []
    assert progress.calls == [
        {
            "op": "report_internal",
            "request_id": "review-pass-1",
            "event": {
                "type": "ACCEPTANCE_SUCCEED",
                "stage_rollout_id": 1001,
                "artifacts": [],
                "acceptances": [
                    {
                        "condition": "人工审核",
                        "passed": True,
                        "reason": "人工审核通过",
                    }
                ],
                "error_msg": "",
            },
        }
    ]


def test_non_member_cannot_approve_product_review() -> None:
    service, todos, products, progress = _service(_todo(), _Products())

    with pytest.raises(SpaceAccessDeniedError):
        asyncio.run(
            service.complete_human_stage(
                todo_id="todo_1",
                stage_instance_id="approval_stage",
                actor_id="outsider",
                summary="人工审核通过",
                idempotency_key="review-outsider",
                result={"approved": True},
            )
        )

    assert products.calls == progress.calls == todos.outcome_calls == []


@pytest.mark.parametrize(
    ("stage_key", "result"),
    [
        ("stage_1__approval", {"approved": False}),
        ("stage_1__approval", {}),
        ("stage_1__approval", {"approved": 1}),
        ("planned_human", {"approved": True}),
    ],
)
def test_member_permission_is_limited_to_explicit_product_approval(
    stage_key: str, result: dict[str, Any]
) -> None:
    service, todos, products, progress = _service(
        _todo(current_stage_instance_id="human_stage"), _Products()
    )
    todos.stage = _stage(
        stage_instance_id="human_stage",
        stage_key=stage_key,
        status=TodoStageStatus.IN_PROGRESS,
    )

    with pytest.raises(TodoStateConflictError, match="stage owner"):
        asyncio.run(
            service.complete_human_stage(
                todo_id="todo_1",
                stage_instance_id="human_stage",
                actor_id="member_1",
                summary="人工审核",
                idempotency_key="review-member",
                result=result,
            )
        )

    assert products.calls == progress.calls == todos.outcome_calls == []


def test_hidden_manual_review_requires_run_finished_runtime_stage() -> None:
    products = _Products(StatusEnum.RUNNING)
    service, _todos, _products, progress = _service(
        _todo(product_collet_id=22, owner_id="owner_1"), products
    )

    try:
        asyncio.run(
            service.complete_human_stage(
                todo_id="todo_1",
                stage_instance_id="approval_stage",
                actor_id="owner_1",
                summary="人工审核通过",
                idempotency_key="review-1",
            )
        )
    except TodoStateConflictError as exc:
        assert str(exc) == "Product stage is not waiting for review"
    else:
        raise AssertionError(
            "a stage that has not finished running must not be approved"
        )
    assert len(products.calls) == 1
    assert progress.calls == []


def test_manual_review_rejection_reports_failure_event() -> None:
    products = _Products(StatusEnum.RUN_FINISHED)
    progress = _Progress()
    service, _todos, _products, progress = _service(
        _todo(product_collet_id=22, owner_id="owner_1"), products, progress=progress
    )

    result = asyncio.run(
        service.complete_human_stage(
            todo_id="todo_1",
            stage_instance_id="approval_stage",
            actor_id="owner_1",
            summary="样本引用不足",
            idempotency_key="review-reject-1",
            result={"approved": False},
        )
    )

    assert result.todo_id == "todo_1"
    assert progress.calls == [
        {
            "op": "report_internal",
            "request_id": "review-reject-1",
            "event": {
                "type": "ACCEPTANCE_FAILED",
                "stage_rollout_id": 1001,
                "artifacts": [],
                "acceptances": [
                    {
                        "condition": "人工审核",
                        "passed": False,
                        "reason": "样本引用不足",
                    }
                ],
                "error_msg": "样本引用不足",
            },
        }
    ]


def test_product_cancel_persists_cancel_and_queues_async_shutdown() -> None:
    products = _Products(StatusEnum.RUNNING)
    cancellations = _Cancellations()
    service, todos, _products, _progress = _service(
        _todo(product_collet_id=22, owner_id="owner_1"), products,
        cancellations=cancellations,
    )

    result = asyncio.run(
        service.cancel_runtime(
            todo_id="todo_1",
            actor_id="owner_1",
            actor_name="郭科",
            reason="No longer needed",
        )
    )

    assert result.todo_id == "todo_1"
    assert cancellations.requests == [
        {
            "todo_id": "todo_1",
            "actor_id": "owner_1",
            "actor_name": "郭科",
            "product_collet_id": 22,
        }
    ]
    assert todos.cancel_calls == [
        {"todo_id": "todo_1", "reason": "No longer needed"}
    ]
    assert products.calls == []


def test_product_cancel_does_not_queue_shutdown_without_a_collet() -> None:
    products = _Products(StatusEnum.RUNNING)
    cancellations = _Cancellations()
    service, todos, _products, _progress = _service(
        _todo(product_collet_id=None, owner_id="owner_1"), products,
        cancellations=cancellations,
    )

    asyncio.run(
        service.cancel_runtime(
            todo_id="todo_1",
            actor_id="owner_1",
            actor_name="郭科",
        )
    )

    assert cancellations.requests == []
    assert len(todos.cancel_calls) == 1


def test_product_cancel_stays_active_when_stop_queue_persist_fails() -> None:
    products = _Products(StatusEnum.RUNNING)
    cancellations = _Cancellations(fail=True)
    service, todos, _products, _progress = _service(
        _todo(product_collet_id=22, owner_id="owner_1"), products,
        cancellations=cancellations,
    )

    with pytest.raises(TodoStateConflictError):
        asyncio.run(
            service.cancel_runtime(
                todo_id="todo_1",
                actor_id="owner_1",
                actor_name="郭科",
            )
        )

    assert todos.cancel_calls == []
