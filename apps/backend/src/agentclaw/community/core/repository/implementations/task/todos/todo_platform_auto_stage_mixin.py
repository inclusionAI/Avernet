"""SQL persistence for materialized platform-auto Todo stages."""

from __future__ import annotations

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoModel,
    TodoStageInstanceModel,
)
from agentclaw.community.core.task.todos.models import TodoMode, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.stage_models import TodoStageRecord
from agentclaw.community.core.task.todos.errors import TodoStateConflictError
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class TodoPlatformAutoStageMixin:
    """Provide delegated-Todo stage reads and idempotent materialization writes."""

    def list_platform_auto_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        if not statuses:
            return ()
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._db.orm_session() as db:
            query = self._scoped_query(db).filter(
                TodoModel.status.in_([status.value for status in statuses]),
                TodoModel.mode == TodoMode.PLATFORM_AUTO.value,
                TodoModel.product_collet_id.isnot(None),
            )
            if excluded_todo_ids:
                query = query.filter(TodoModel.todo_id.notin_(excluded_todo_ids))
            rows = query.order_by(*self._scan_order(db)).limit(limit).all()
            return tuple(row.to_record() for row in rows)

    def upsert_platform_auto_stages(
        self, *, todo_id: str, stages: tuple[TodoStageRecord, ...]
    ) -> tuple[TodoStageRecord, ...]:
        if not stages:
            return ()
        validated = _validated_platform_auto_stages(stages)
        with self._transaction() as db:
            todo = self._require_todo(db, todo_id=todo_id, lock=True)
            if todo.mode != TodoMode.PLATFORM_AUTO.value:
                raise TodoStateConflictError(
                    "Only platform_auto Todos can materialize DSL stages"
                )
            existing_rows = (
                db.query(TodoStageInstanceModel)
                .filter(
                    TodoStageInstanceModel.todo_id == todo_id,
                    TodoStageInstanceModel.env == get_current_env(),
                    TodoStageInstanceModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .all()
            )
            existing_by_key = {row.stage_key: row for row in existing_rows}
            materialized: list[TodoStageInstanceModel] = []
            for stage in validated:
                row = existing_by_key.get(stage.stage_key)
                if row is None:
                    row = self._stage_model(todo_id=todo_id, stage=stage)
                    db.add(row)
                else:
                    _update_stage_projection(row, stage)
                materialized.append(row)
            db.flush()
            return tuple(row.to_record() for row in materialized)

    @classmethod
    def _scan_order(cls, db):
        from sqlalchemy import asc

        return asc(TodoModel.gmt_create), asc(TodoModel.id)


def _validated_platform_auto_stages(
    stages: tuple[TodoStageRecord, ...],
) -> tuple[TodoStageRecord, ...]:
    seen: set[str] = set()
    for stage in stages:
        if not stage.stage_key.strip() or len(stage.stage_key) > 256:
            raise TodoStateConflictError("DSL stage key is invalid")
        if stage.stage_key in seen:
            raise TodoStateConflictError("DSL stage keys must be unique")
        seen.add(stage.stage_key)
        if not stage.stage_instance_id.strip() or len(stage.stage_instance_id) != 64:
            raise TodoStateConflictError("DSL stage instance id is invalid")
        if not stage.stage_name.strip():
            raise TodoStateConflictError("DSL stage name is required")
    return stages


def _update_stage_projection(
    row: TodoStageInstanceModel, stage: TodoStageRecord
) -> None:
    row.template_version_id = stage.template_version_id
    row.stage_order = stage.stage_order
    row.stage_name = stage.stage_name
    row.purpose = stage.purpose
    row.stage_kind = stage.stage_kind
    row.executor_binding_key = stage.executor_binding_key
    row.executor_subject_type = stage.executor_subject_type
    row.executor_subject_id = stage.executor_subject_id
    row.executor_subject_name = stage.executor_subject_name
    row.owner_binding_key = stage.owner_binding_key
    row.owner_user_id = stage.owner_user_id
    row.owner_user_name = stage.owner_user_name
    row.completion_gate_json = stage.completion_gate_json
    row.status = stage.status.value
    row.collab_context_id = None
    row.pending_action_kind = (
        stage.pending_action_kind.value
        if stage.pending_action_kind is not None
        else None
    )
    row.state_reason = stage.state_reason
    row.requested_action = stage.requested_action
    row.started_at = None
    row.completed_at = None
