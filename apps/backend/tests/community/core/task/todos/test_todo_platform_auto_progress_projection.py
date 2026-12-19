from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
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
    RolloutList,
    StageRolloutDetails,
)
from agentclaw.community.core.task.todos.models import (
    TodoMode,
    TodoRecord,
    TodoStatus,
)
from agentclaw.community.core.task.todos.platform_auto_progress_projection_service import (
    TodoPlatformAutoProgressProjectionService,
)
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    TODO_PROGRESS_PHASE_MODEL_VERSION,
    TodoProgressCursorRecord,
    TodoProgressProjectionStepRecord,
    TodoProgressPhase,
)
from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressIncrement,
    TodoProgressLLMUnavailableError,
)

NOW = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)


def _stage(stage_rollout_id: int, name: str = "第一棒") -> StageRollout:
    return StageRollout(
        name=name,
        stage_rollout_id=stage_rollout_id,
        status=StatusEnum.RUNNING,
        assignee_type="bot",
        assignee_uuid="bot_1",
        input="执行第一棒",
        session_id=f"session_{stage_rollout_id}",
        artifacts=[],
        acceptances=[],
        error_msg="",
        created_at="2026-12-12T08:00:00Z",
        updated_at="2026-12-12T08:01:00Z",
    )


def _rollout(*stages: StageRollout, rollout_id: int = 301) -> ColletRollout:
    return ColletRollout(
        collet_id=22,
        rollout_id=rollout_id,
        stages=list(stages),
        content="journey",
        status=StatusEnum.RUNNING,
    )


def _runtime(*stages: StageRollout) -> RolloutList:
    return RolloutList(
        [_rollout(*stages)], revision=1, current_rollout_id=301, stopped=False
    )


def _todo() -> TodoRecord:
    return TodoRecord(
        todo_id="todo_1",
        space_id=7,
        title="delegate",
        description="",
        bot_id="",
        bot_name="",
        status=TodoStatus.IN_PROGRESS,
        collab_context_id=None,
        created_by="creator",
        created_at=NOW,
        updated_at=NOW,
        product_collet_id=22,
        owner_id="creator",
        owner_name="Creator",
        mode=TodoMode.PLATFORM_AUTO,
    )


@dataclass
class _Todos:
    todo: TodoRecord
    upserted: list[tuple[str, tuple[Any, ...]]]

    def list_platform_auto_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        if self.todo.todo_id in excluded_todo_ids:
            return ()
        return (self.todo,)[:limit]

    def upsert_platform_auto_stages(
        self, *, todo_id: str, stages: tuple[Any, ...]
    ) -> tuple[Any, ...]:
        self.upserted.append((todo_id, stages))
        return tuple(stages)


class _Products:
    def __init__(self, value: Any) -> None:
        self.value = value
        self.calls = 0

    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> Any:
        assert collet_id == 22
        assert all_rollout is True
        self.calls += 1
        return self.value

    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ) -> StageRolloutDetails:
        return StageRolloutDetails(
            stage_rollout_id=stage_rollout_id,
            session_id=f"session_{stage_rollout_id}",
            messages=[
                {
                    "message_id": f"m{stage_rollout_id}",
                    "text": "执行进展",
                    "created_at": "2026-12-12T08:01:00Z",
                }
            ],
            bound=True,
            limit=limit,
            complete=True,
        )


class _Projection:
    def __init__(self) -> None:
        self.steps: list[TodoProgressProjectionStepRecord] = []
        self.cursors: dict[int, TodoProgressCursorRecord] = {}
        self.touches = 0

    def get_cursor(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> TodoProgressCursorRecord | None:
        cursor = self.cursors.get(stage_rollout_id)
        if cursor is not None:
            cursor = replace(cursor, todo_id=todo_id)
        return cursor

    def list_steps(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> tuple[TodoProgressProjectionStepRecord, ...]:
        return tuple(
            step
            for step in self.steps
            if step.todo_id == todo_id and step.stage_rollout_id == stage_rollout_id
        )

    def upsert_step(
        self,
        *,
        progress_step_id: str,
        todo_id: str,
        stage_rollout_id: int,
        stage_code: str,
        status: TodoProgressStageStatus,
        title: str,
        detail: str,
        occurred_at: str,
        model_version: str,
        last_message_id: str,
        last_message_digest: str,
        previous_summary: str,
        previous_ongoing: str,
        last_seen_at: datetime,
    ) -> TodoProgressProjectionStepRecord:
        existing = next(
            (step for step in self.steps if step.progress_step_id == progress_step_id),
            None,
        )
        record = TodoProgressProjectionStepRecord(
            progress_step_id=progress_step_id,
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            status=status,
            title=title,
            detail=detail,
            occurred_at=occurred_at,
            model_version=model_version,
            created_at=NOW,
            updated_at=last_seen_at,
        )
        if existing is None:
            self.steps.append(record)
        else:
            self.steps[self.steps.index(existing)] = record
        self.cursors[stage_rollout_id] = TodoProgressCursorRecord(
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
            updated_at=last_seen_at,
        )
        return record

    def touch_cursor(
        self,
        *,
        todo_id: str,
        stage_rollout_id: int,
        stage_code: str,
        last_message_id: str,
        last_message_digest: str,
        previous_summary: str,
        previous_ongoing: str,
        last_seen_at: datetime,
    ) -> TodoProgressCursorRecord:
        self.touches += 1
        self.cursors[stage_rollout_id] = TodoProgressCursorRecord(
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
            updated_at=last_seen_at,
        )
        return self.cursors[stage_rollout_id]


class _LLM:
    def __init__(self) -> None:
        self.calls = 0

    async def summarize_progress(
        self,
        *,
        stage_name: str,
        stage_status: str,
        previous_phase: TodoProgressPhase | None,
        previous_summary: str,
        previous_ongoing: str,
        milestones: tuple[str, ...],
        messages: list[Any],
        now: datetime,
    ) -> TodoProgressIncrement:
        self.calls += 1
        return TodoProgressIncrement(
            phase=previous_phase or TodoProgressPhase.EXECUTION,
            summary=f"{stage_name}进展",
            ongoing="正在执行",
            model_version=TODO_PROGRESS_PHASE_MODEL_VERSION,
        )


class _UnavailableLLM:
    def __init__(self) -> None:
        self.calls = 0

    async def summarize_progress(
        self,
        *,
        stage_name: str,
        stage_status: str,
        previous_phase: TodoProgressPhase | None,
        previous_summary: str,
        previous_ongoing: str,
        milestones: tuple[str, ...],
        messages: list[Any],
        now: datetime,
    ) -> TodoProgressIncrement:
        self.calls += 1
        raise TodoProgressLLMUnavailableError("progress summarizer is unavailable")


def _service(
    products: _Products,
    projection: _Projection,
    todos: _Todos,
    llm: _LLM,
) -> TodoPlatformAutoProgressProjectionService:
    return TodoPlatformAutoProgressProjectionService(
        todos=todos,
        product_profiles=products,
        projection=projection,
        llm=llm,
    )


def test_materializes_dsl_stage_identity_and_progress_rows() -> None:
    products = _Products(_runtime(_stage(101), _stage(102, "第二棒")))
    projection = _Projection()
    todos = _Todos(_todo(), [])
    llm = _LLM()

    summary, failures = asyncio.run(
        _service(products, projection, todos, llm).execute_once(
            now=NOW, batch_size=10, message_limit=20
        )
    )

    assert summary == {"inspected": 1, "updated": 1, "failed": 0}
    assert failures == ()
    assert todos.upserted[0][0] == "todo_1"
    identity_rows = todos.upserted[0][1]
    assert [row.stage_key for row in identity_rows] == ["第一棒", "第二棒"]
    identities = {row.stage_instance_id for row in identity_rows}
    assert len(identities) == 2
    assert all(
        identity.startswith("dsl_") and len(identity) == 64 for identity in identities
    )
    assert [step.stage_rollout_id for step in projection.steps] == [101, 102]
    assert [step.stage_code for step in projection.steps] == ["第一棒", "第二棒"]
    assert llm.calls == 2


def test_repeated_runs_are_digest_idempotent() -> None:
    products = _Products(_runtime(_stage(101)))
    projection = _Projection()
    todos = _Todos(_todo(), [])
    llm = _LLM()
    service = _service(products, projection, todos, llm)

    asyncio.run(service.execute_once(now=NOW, batch_size=10, message_limit=20))
    asyncio.run(service.execute_once(now=NOW, batch_size=10, message_limit=20))

    assert llm.calls == 1
    assert len(projection.steps) == 1
    assert projection.touches == 1
    assert len(todos.upserted) == 2


def test_pending_dsl_collet_does_not_materialize_stages() -> None:
    products = _Products(
        RolloutList([], revision=1, current_rollout_id=None, stopped=False)
    )
    projection = _Projection()
    todos = _Todos(_todo(), [])
    llm = _LLM()

    summary, failures = asyncio.run(
        _service(products, projection, todos, llm).execute_once(
            now=NOW, batch_size=10, message_limit=20
        )
    )

    assert summary == {"inspected": 1, "updated": 0, "failed": 0}
    assert failures == ()
    assert todos.upserted == []
    assert projection.steps == []
    assert llm.calls == 0


def test_repeated_stage_names_reuse_identity_but_keep_rollout_progress() -> None:
    products = _Products(
        RolloutList(
            [
                _rollout(_stage(101), rollout_id=301),
                _rollout(_stage(201), rollout_id=302),
            ],
            revision=2,
            current_rollout_id=302,
            stopped=False,
        )
    )
    projection = _Projection()
    todos = _Todos(_todo(), [])
    llm = _LLM()

    summary, failures = asyncio.run(
        _service(products, projection, todos, llm).execute_once(
            now=NOW, batch_size=10, message_limit=20
        )
    )

    assert summary == {"inspected": 1, "updated": 1, "failed": 0}
    assert failures == ()
    assert len(todos.upserted) == 1
    assert len(todos.upserted[0][1]) == 1
    assert [step.stage_rollout_id for step in projection.steps] == [101, 201]


def test_platform_auto_projection_skips_todo_and_does_not_alert_when_llm_disabled(
    caplog,
) -> None:
    caplog.set_level(logging.WARNING, logger="start")
    products = _Products(_runtime(_stage(101)))
    projection = _Projection()
    todos = _Todos(_todo(), [])
    llm = _UnavailableLLM()

    summary, failures = asyncio.run(
        _service(products, projection, todos, llm).execute_once(
            now=NOW, batch_size=10, message_limit=20
        )
    )

    assert summary == {"inspected": 1, "updated": 0, "failed": 0}
    assert failures == ()
    assert llm.calls == 1
    assert projection.cursors == {}
    assert projection.touches == 0
    assert projection.steps == []
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message.startswith(
            "[todo][platform-auto-projection] skip summarize todo_id=todo_1 "
            "stage_rollout_id=101 reason=llm_disabled"
        )
        for message in messages
    )
    assert all(record.levelno < logging.ERROR for record in caplog.records)
