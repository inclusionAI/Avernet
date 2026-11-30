from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ReviewApprovalResult,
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

    def get_todo(self, **_: Any) -> TodoRecord:
        return self.todo

    def list_stages(self, **_: Any) -> tuple[TodoStageRecord, ...]:
        return (self.stage,)

    def apply_stage_outcome(self, **outcome: Any) -> TodoRecord:
        self.outcome_calls.append(outcome)
        return self.todo


class _Spaces:
    def require_space_member(self, **_: Any) -> None:
        return None

    def get_space_role(self, **_: Any) -> str:
        return "member"


class _Products:
    def __init__(self, status: StatusEnum = StatusEnum.REVIEWING) -> None:
        self.status = status
        self.calls: list[dict[str, Any]] = []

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
            False,
        )

    async def approve_stage_review(
        self, stage_rollout_id: int, review_id: str
    ) -> ReviewApprovalResult:
        self.calls.append(
            {
                "op": "approve_stage_review",
                "stage_rollout_id": stage_rollout_id,
                "review_id": review_id,
            }
        )
        return ReviewApprovalResult(stage_rollout_id, 5)


def _service(
    todo: TodoRecord,
    products: _Products,
) -> tuple[TodoStageService, _Todos, _Products]:
    todos = _Todos(todo)
    return (
        TodoStageService(
            repository=todos,
            space_access=_Spaces(),
            product_profiles=products,
        ),
        todos,
        products,
    )


def test_hidden_product_approval_completes_and_notifies_protocol() -> None:
    products = _Products()
    service, todos, _products = _service(_todo(product_collet_id=22), products)

    result = asyncio.run(
        service.complete_human_stage(
            todo_id="todo_1",
            stage_instance_id="approval_stage",
            actor_id="owner_1",
            summary="人工审核通过",
            idempotency_key="review-1",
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
        },
        {
            "op": "approve_stage_review",
            "stage_rollout_id": 1001,
            "review_id": "review-1",
        },
    ]
    assert todos.outcome_calls == []


def test_hidden_product_approval_requires_reviewing_runtime_stage() -> None:
    products = _Products(StatusEnum.RUNNING)
    service, _todos, _products = _service(_todo(product_collet_id=22), products)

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
        raise AssertionError("a non-reviewing stage must not be approved")
    assert len(products.calls) == 1
