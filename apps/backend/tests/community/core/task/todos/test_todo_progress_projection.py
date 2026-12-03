from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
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
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.progress_models import TodoProgressStageStatus
from agentclaw.community.core.task.todos.progress_projection_models import (
    TODO_PROGRESS_PHASE_MODEL_VERSION,
    TodoProgressCursorRecord,
    TodoProgressProjectionStepRecord,
)
from agentclaw.community.core.task.todos.progress_projection_service import (
    TodoProgressProjectionService,
)
from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressIncrement,
    TodoProgressPhase,
)

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _render(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def _runtime_stage(
    *,
    status: StatusEnum = StatusEnum.RUNNING,
    session_id: str = "session_1",
    name: str = "stage_1",
    stage_rollout_id: int = 101,
) -> StageRollout:
    return StageRollout(
        name=name,
        stage_rollout_id=stage_rollout_id,
        status=status,
        assignee_type="bot",
        assignee_uuid="bot_1",
        input="work",
        session_id=session_id,
        artifacts=[],
        acceptances=[],
        error_msg="",
    )


def _rollout(
    *,
    status: StatusEnum = StatusEnum.RUNNING,
    session_id: str = "session_1",
    name: str = "stage_1",
    stage_rollout_id: int = 101,
) -> RolloutList:
    rollout = ColletRollout(
        collet_id=22,
        rollout_id=301,
        stages=[
            _runtime_stage(
                status=status,
                session_id=session_id,
                name=name,
                stage_rollout_id=stage_rollout_id,
            )
        ],
        content="work",
        status=status,
    )
    return RolloutList([rollout], revision=1, current_rollout_id=301, stopped=False)


def _todo(
    status: TodoStatus = TodoStatus.IN_PROGRESS,
    *,
    todo_id: str = "todo_1",
) -> TodoRecord:
    return TodoRecord(
        todo_id=todo_id,
        space_id=7,
        title="Work",
        description="Work",
        bot_id="team_1",
        bot_name="Team",
        status=status,
        collab_context_id=None,
        created_by="user_1",
        created_at=NOW,
        updated_at=NOW,
        template_id="team_1",
        template_version_id="rev_1",
        product_collet_id=22,
    )


class _Todos:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo

    def list_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        offset: int = 0,
    ) -> tuple[TodoRecord, ...]:
        assert statuses == (TodoStatus.IN_PROGRESS,)
        assert limit == 10
        assert offset == 0
        return (self.todo,) if self.todo.status in statuses else ()


class _Products:
    def __init__(
        self,
        rollouts: RolloutList,
        messages: list[dict[str, str]],
    ) -> None:
        self.rollouts = rollouts
        self.messages = messages
        self.queried_stage_rollout_ids: list[int] = []

    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> RolloutList:
        assert collet_id == 22
        assert all_rollout is True
        return self.rollouts

    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ) -> StageRolloutDetails:
        self.queried_stage_rollout_ids.append(stage_rollout_id)
        stage = next(
            stage
            for rollout in self.rollouts
            for stage in rollout.stages
            if stage.stage_rollout_id == stage_rollout_id
        )
        return StageRolloutDetails(
            stage_rollout_id=stage_rollout_id,
            session_id=stage.session_id,
            messages=list(self.messages),
            bound=True,
            limit=limit,
            complete=True,
        )


class _Projection:
    def __init__(self) -> None:
        self.steps: list[TodoProgressProjectionStepRecord] = []
        self.cursor: TodoProgressCursorRecord | None = None
        self.touches = 0

    def get_cursor(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> TodoProgressCursorRecord | None:
        return self.cursor

    def list_steps(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> tuple[TodoProgressProjectionStepRecord, ...]:
        return tuple(self.steps)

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
        for index, existing in enumerate(self.steps):
            if existing.progress_step_id != progress_step_id:
                if existing.status is not TodoProgressStageStatus.COMPLETED:
                    self.steps[index] = replace(
                        existing,
                        status=TodoProgressStageStatus.COMPLETED,
                    )
                continue
            record = replace(
                existing,
                stage_code=stage_code,
                status=status,
                title=title,
                detail=detail,
                occurred_at=occurred_at,
                model_version=model_version,
                updated_at=NOW,
            )
            self.steps[index] = record
            break
        else:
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
                updated_at=NOW,
            )
            self.steps.append(record)
        self.cursor = TodoProgressCursorRecord(
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
            updated_at=NOW,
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
        self.cursor = TodoProgressCursorRecord(
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
            updated_at=NOW,
        )
        return self.cursor


class _LLM:
    def __init__(
        self,
        phases: tuple[TodoProgressPhase, ...] = (TodoProgressPhase.EXECUTION,),
    ) -> None:
        self.calls = 0
        self.message_counts: list[int] = []
        self.phases = phases
        self.contexts: list[tuple[TodoProgressPhase | None, tuple[str, ...]]] = []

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
        self.contexts.append((previous_phase, milestones))
        self.message_counts.append(len(messages))
        phase = self.phases[min(self.calls, len(self.phases) - 1)]
        self.calls += 1
        return TodoProgressIncrement(
            phase=phase,
            summary=f"完成新增步骤 {len(messages)}",
            ongoing="正在等待下一批消息",
            model_version=TODO_PROGRESS_PHASE_MODEL_VERSION,
        )


class _BrokenProducts(_Products):
    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> RolloutList:
        raise RuntimeError("sensitive provider failure")


class _NoopLLM:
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
            phase=previous_phase or TodoProgressPhase.ANALYSIS,
            summary="",
            ongoing=previous_ongoing or "暂无新增信息",
            model_version=TODO_PROGRESS_PHASE_MODEL_VERSION,
        )


def _service(
    products: _Products,
    llm: _LLM | _NoopLLM,
    todo: TodoRecord = _todo(),
) -> tuple[TodoProgressProjectionService, _Projection]:
    projection = _Projection()
    return (
        TodoProgressProjectionService(
            todos=_Todos(todo),
            product_profiles=products,
            projection=projection,
            llm=llm,
        ),
        projection,
    )


def test_projection_appends_one_differential_summary_step(caplog) -> None:
    caplog.set_level(logging.INFO, logger="start")
    products = _Products(_rollout(), [{"message_id": "m1", "text": "完成 X"}])
    llm = _LLM()
    service, projection = _service(products, llm)

    summary, failures = _render(
        service.execute_once(now=NOW, batch_size=10, message_limit=20)
    )

    assert summary == {
        "inspected": 1,
        "updated": 1,
        "failed": 0,
        "next_offset": 0,
    }
    assert failures == ()
    assert llm.calls == 1
    assert len(projection.steps) == 1
    assert projection.steps[0].status is TodoProgressStageStatus.IN_PROGRESS
    assert projection.steps[0].title == "完成新增步骤 1"
    assert projection.steps[0].detail == ""
    assert projection.cursor is not None
    assert projection.cursor.previous_summary == "完成新增步骤 1"
    assert projection.cursor.previous_ongoing == "正在等待下一批消息"
    assert any(
        (
            "[todo][progress-projection] appended summary step "
            "todo_id=todo_1 stage_rollout_id=101 step_id=tps_"
            f"{projection.steps[0].progress_step_id.removeprefix('tps_')} "
            f"stage_code=stage_1 status={TodoProgressStageStatus.IN_PROGRESS.value} "
            f"occurred_at={projection.steps[0].occurred_at}"
        )
        in record.getMessage()
        for record in caplog.records
    )


def test_projection_prefers_running_stage_over_earlier_finished_stage() -> None:
    rollout = ColletRollout(
        collet_id=22,
        rollout_id=301,
        stages=[
            _runtime_stage(status=StatusEnum.RUN_FINISHED),
            _runtime_stage(
                status=StatusEnum.RUNNING,
                session_id="session_2",
                name="stage_2",
                stage_rollout_id=202,
            ),
        ],
        content="work",
        status=StatusEnum.RUNNING,
    )
    products = _Products(
        RolloutList([rollout], revision=1, current_rollout_id=301, stopped=False),
        [{"message_id": "m2", "text": "第二阶段正在执行"}],
    )
    llm = _LLM()
    service, projection = _service(products, llm)

    summary, failures = _render(
        service.execute_once(now=NOW, batch_size=10, message_limit=20)
    )

    assert summary == {
        "inspected": 1,
        "updated": 1,
        "failed": 0,
        "next_offset": 0,
    }
    assert failures == ()
    assert products.queried_stage_rollout_ids == [202]
    assert len(projection.steps) == 1
    assert projection.steps[0].stage_rollout_id == 202
    assert projection.steps[0].stage_code == "stage_2"


def test_projection_falls_back_to_latest_finished_stage_without_live_stage() -> None:
    rollout = ColletRollout(
        collet_id=22,
        rollout_id=301,
        stages=[
            _runtime_stage(status=StatusEnum.RUN_FINISHED),
            _runtime_stage(
                status=StatusEnum.RUN_FINISHED,
                session_id="session_2",
                name="stage_2",
                stage_rollout_id=202,
            ),
        ],
        content="work",
        status=StatusEnum.RUN_FINISHED,
    )
    products = _Products(
        RolloutList([rollout], revision=1, current_rollout_id=301, stopped=False),
        [{"message_id": "m1", "text": "阶段执行完成"}],
    )
    llm = _LLM()
    service, projection = _service(products, llm)

    summary, failures = _render(
        service.execute_once(now=NOW, batch_size=10, message_limit=20)
    )

    assert summary == {
        "inspected": 1,
        "updated": 1,
        "failed": 0,
        "next_offset": 0,
    }
    assert failures == ()
    assert products.queried_stage_rollout_ids == [202]
    assert len(projection.steps) == 1
    assert projection.steps[0].stage_code == "stage_2"
    assert projection.steps[0].status is TodoProgressStageStatus.PENDING_ACTION


def test_projection_updates_the_same_phase_instead_of_appending_a_log() -> None:
    products = _Products(
        _rollout(),
        [
            {
                "message_id": "m1",
                "text": "开始编码",
                "created_at": "2026-11-27T10:00:00+00:00",
            }
        ],
    )
    llm = _LLM((TodoProgressPhase.EXECUTION, TodoProgressPhase.EXECUTION))
    service, projection = _service(products, llm)

    _render(service.execute_once(now=NOW, batch_size=10, message_limit=20))
    products.messages.append(
        {
            "message_id": "m2",
            "text": "完成核心实现",
            "created_at": "2026-11-27T10:05:00+00:00",
        }
    )
    _render(service.execute_once(now=NOW, batch_size=10, message_limit=20))

    assert len(projection.steps) == 1
    assert projection.steps[0].title == "完成新增步骤 1"
    assert projection.steps[0].status is TodoProgressStageStatus.IN_PROGRESS
    assert projection.steps[0].occurred_at == "2026-11-27T10:05:00+00:00"
    assert llm.message_counts == [1, 1]
    assert llm.contexts[1] == (
        TodoProgressPhase.EXECUTION,
        ("完成新增步骤 1",),
    )


def test_projection_creates_a_new_step_only_when_phase_changes() -> None:
    products = _Products(_rollout(), [{"message_id": "m1", "text": "定位问题"}])
    llm = _LLM((TodoProgressPhase.ANALYSIS, TodoProgressPhase.EXECUTION))
    service, projection = _service(products, llm)

    _render(service.execute_once(now=NOW, batch_size=10, message_limit=20))
    products.messages.append({"message_id": "m2", "text": "开始开发"})
    _render(service.execute_once(now=NOW, batch_size=10, message_limit=20))

    assert len(projection.steps) == 2
    assert [step.status for step in projection.steps] == [
        TodoProgressStageStatus.COMPLETED,
        TodoProgressStageStatus.IN_PROGRESS,
    ]
    assert [step.model_version for step in projection.steps] == [
        "todo-progress-phase-v1:analysis",
        "todo-progress-phase-v1:execution",
    ]
    assert llm.message_counts == [1, 1]


def test_unchanged_message_set_skips_llm_and_touches_cursor_only() -> None:
    messages = [{"message_id": "m1", "text": "完成 X"}]
    products = _Products(_rollout(), messages)
    llm = _NoopLLM()
    service, projection = _service(products, llm)

    _render(service.execute_once(now=NOW, batch_size=10, message_limit=20))
    snapshot = projection.cursor
    assert snapshot is not None
    summary, _ = _render(
        service.execute_once(
            now=datetime(2026, 11, 27, 12, 5, tzinfo=timezone.utc),
            batch_size=10,
            message_limit=20,
        )
    )

    assert llm.calls == 1
    assert snapshot.last_seen_at == NOW
    assert projection.touches == 2
    assert len(projection.steps) == 0
    assert summary == {
        "inspected": 1,
        "updated": 0,
        "failed": 0,
        "next_offset": 0,
    }
    assert projection.cursor is not None
    assert projection.cursor.last_seen_at != NOW


def test_completed_stage_is_not_scanned() -> None:
    products = _Products(
        _rollout(status=StatusEnum.ACCEPTANCE_SUCCEED, session_id=""),
        [{"message_id": "m1", "text": "完成"}],
    )
    llm = _LLM()
    service, projection = _service(products, llm)

    summary, failures = _render(
        service.execute_once(now=NOW, batch_size=10, message_limit=20)
    )

    assert summary == {
        "inspected": 1,
        "updated": 0,
        "failed": 0,
        "next_offset": 0,
    }
    assert failures == ()
    assert llm.calls == 0
    assert len(projection.steps) == 0


def test_todo_without_collet_is_ignored() -> None:
    products = _Products(_rollout(), [])
    llm = _LLM()
    service, projection = _service(
        products,
        llm,
        todo=TodoRecord(
            todo_id="todo_1",
            space_id=7,
            title="Work",
            description="Work",
            bot_id="team_1",
            bot_name="Team",
            status=TodoStatus.IN_PROGRESS,
            collab_context_id=None,
            created_by="user_1",
            created_at=NOW,
            updated_at=NOW,
            template_id="team_1",
            template_version_id="rev_1",
            product_collet_id=None,
        ),
    )

    summary, failures = _render(
        service.execute_once(now=NOW, batch_size=10, message_limit=20)
    )

    assert summary == {
        "inspected": 1,
        "updated": 0,
        "failed": 0,
        "next_offset": 0,
    }
    assert failures == ()
    assert llm.calls == 0
    assert len(projection.steps) == 0


def test_projection_failure_is_isolated_and_logged_without_payload(caplog) -> None:
    caplog.set_level(logging.ERROR, logger="start")
    service, _projection = _service(_BrokenProducts(_rollout(), []), _LLM())

    summary, failures = _render(
        service.execute_once(now=NOW, batch_size=10, message_limit=20)
    )

    assert summary == {
        "inspected": 1,
        "updated": 0,
        "failed": 1,
        "next_offset": 0,
    }
    assert failures == ("todo_1",)
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message.startswith(
            "[todo][progress-projection] projection failed todo_id=todo_1 "
            "error_type=RuntimeError error_site="
        )
        for message in messages
    )
    assert all("sensitive provider failure" not in message for message in messages)


class _PagedTodos:
    def __init__(self, todos: tuple[TodoRecord, ...]) -> None:
        self.todos = todos

    def list_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        offset: int = 0,
    ) -> tuple[TodoRecord, ...]:
        assert statuses == (TodoStatus.IN_PROGRESS,)
        return tuple(self.todos[offset : offset + limit])


class _KeyedProjection:
    """In-memory projection keyed by Todo and Stage rollout."""

    def __init__(self) -> None:
        self.steps: list[TodoProgressProjectionStepRecord] = []
        self.cursors: dict[tuple[str, int], TodoProgressCursorRecord] = {}
        self.touches = 0

    @staticmethod
    def _key(todo_id: str, stage_rollout_id: int) -> tuple[str, int]:
        return todo_id, stage_rollout_id

    def get_cursor(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> TodoProgressCursorRecord | None:
        return self.cursors.get(self._key(todo_id, stage_rollout_id))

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
        for index, existing in enumerate(self.steps):
            if (
                existing.todo_id == todo_id
                and existing.stage_rollout_id == stage_rollout_id
                and existing.progress_step_id != progress_step_id
                and existing.status is not TodoProgressStageStatus.COMPLETED
            ):
                self.steps[index] = replace(
                    existing, status=TodoProgressStageStatus.COMPLETED
                )
        for index, existing in enumerate(self.steps):
            if existing.progress_step_id == progress_step_id:
                record = replace(
                    existing,
                    stage_code=stage_code,
                    status=status,
                    title=title,
                    detail=detail,
                    occurred_at=occurred_at,
                    model_version=model_version,
                    updated_at=NOW,
                )
                self.steps[index] = record
                break
        else:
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
                updated_at=NOW,
            )
            self.steps.append(record)
        self.cursors[self._key(todo_id, stage_rollout_id)] = TodoProgressCursorRecord(
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
            updated_at=NOW,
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
        cursor = TodoProgressCursorRecord(
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
            updated_at=NOW,
        )
        self.cursors[self._key(todo_id, stage_rollout_id)] = cursor
        return cursor


def test_projection_rotates_scan_offset_across_batches_to_cover_all_todos() -> None:
    todos = (
        _todo(todo_id="todo_1"),
        _todo(todo_id="todo_2"),
        _todo(todo_id="todo_3"),
    )
    projection = _KeyedProjection()
    llm = _LLM()
    service = TodoProgressProjectionService(
        todos=_PagedTodos(todos),
        product_profiles=_Products(
            _rollout(), [{"message_id": "m1", "text": "进行中"}]
        ),
        projection=projection,
        llm=llm,
    )

    first, _ = _render(
        service.execute_once(now=NOW, batch_size=2, message_limit=20, offset=0)
    )
    second, _ = _render(
        service.execute_once(now=NOW, batch_size=2, message_limit=20, offset=2)
    )

    assert first == {
        "inspected": 2,
        "updated": 2,
        "failed": 0,
        "next_offset": 2,
    }
    assert second == {
        "inspected": 1,
        "updated": 1,
        "failed": 0,
        "next_offset": 0,
    }
    assert {step.todo_id for step in projection.steps} == {
        "todo_1",
        "todo_2",
        "todo_3",
    }
    assert llm.calls == 3


def test_projection_ignores_non_running_todo_statuses() -> None:
    for status in (
        TodoStatus.NOT_STARTED,
        TodoStatus.PENDING_ACTION,
        TodoStatus.COMPLETED,
        TodoStatus.INTERRUPTED,
        TodoStatus.CANCELLED,
    ):
        llm = _LLM()
        service, projection = _service(
            _Products(_rollout(), [{"message_id": "m1", "text": "旧消息"}]),
            llm,
            todo=_todo(status=status),
        )

        summary, failures = _render(
            service.execute_once(now=NOW, batch_size=10, message_limit=20)
        )

        assert summary == {
            "inspected": 0,
            "updated": 0,
            "failed": 0,
            "next_offset": 0,
        }
        assert failures == ()
        assert llm.calls == 0
        assert projection.steps == []


def test_rerun_stage_uses_a_new_rollout_cursor_and_keeps_old_steps() -> None:
    projection = _KeyedProjection()
    first_products = _Products(
        _rollout(name="stage_1", stage_rollout_id=101),
        [{"message_id": "m1", "text": "第一次执行"}],
    )
    first_llm = _LLM()
    first_service = TodoProgressProjectionService(
        todos=_Todos(_todo()),
        product_profiles=first_products,
        projection=projection,
        llm=first_llm,
    )

    _render(first_service.execute_once(now=NOW, batch_size=10, message_limit=20))

    second_products = _Products(
        _rollout(name="stage_1", stage_rollout_id=202),
        [
            {"message_id": "m1", "text": "第一次执行"},
            {"message_id": "m2", "text": "重跑后的新进展"},
        ],
    )
    second_llm = _LLM()
    second_service = TodoProgressProjectionService(
        todos=_Todos(_todo()),
        product_profiles=second_products,
        projection=projection,
        llm=second_llm,
    )

    _render(second_service.execute_once(now=NOW, batch_size=10, message_limit=20))

    assert [step.stage_rollout_id for step in projection.steps] == [101, 202]
    assert second_llm.message_counts == [2]
    assert projection.cursors[("todo_1", 101)].last_message_id == "m1"
    assert projection.cursors[("todo_1", 202)].last_message_id == "m2"
