"""SQLAlchemy persistence for phase-stable Todo Product progress projections."""

from __future__ import annotations

from datetime import datetime, timezone

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoProgressCursorModel,
    TodoProgressProjectionStepModel,
)
from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
    TodoProgressProjectionRepositoryProtocol,
)
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    MAX_TODO_PROGRESS_STAGE_CODE_LENGTH,
    TodoProgressCursorRecord,
    TodoProgressProjectionStepRecord,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class TodoProgressProjectionRepository(TodoProgressProjectionRepositoryProtocol):
    """Persist session scan cursors and phase-stable summarized child steps."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def _transaction(self):
        transactional = getattr(self._db, "transactional_orm_session", None)
        return transactional() if transactional is not None else self._db.orm_session()

    @staticmethod
    def _scope(query, model):
        return query.filter(
            model.env == get_current_env(),
            model.avernet_tenant == get_current_avernet_tenant(),
        )

    @classmethod
    def _cursor_query(cls, db, *, todo_id: str, stage_rollout_id: int):
        return cls._scope(
            db.query(TodoProgressCursorModel), TodoProgressCursorModel
        ).filter(
            TodoProgressCursorModel.todo_id == todo_id,
            TodoProgressCursorModel.stage_rollout_id == stage_rollout_id,
        )

    def get_cursor(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> TodoProgressCursorRecord | None:
        with self._db.orm_session() as db:
            row = self._cursor_query(
                db, todo_id=todo_id, stage_rollout_id=stage_rollout_id
            ).one_or_none()
            return row.to_record() if row is not None else None

    def list_steps(
        self, *, todo_id: str, stage_rollout_id: int
    ) -> tuple[TodoProgressProjectionStepRecord, ...]:
        with self._db.orm_session() as db:
            rows = (
                self._scope(
                    db.query(TodoProgressProjectionStepModel),
                    TodoProgressProjectionStepModel,
                )
                .filter(
                    TodoProgressProjectionStepModel.todo_id == todo_id,
                    TodoProgressProjectionStepModel.stage_rollout_id
                    == stage_rollout_id,
                )
                .order_by(
                    TodoProgressProjectionStepModel.gmt_create,
                    TodoProgressProjectionStepModel.id,
                )
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def list_steps_for_stage_rollouts(
        self, *, todo_id: str, stage_rollout_ids: tuple[int, ...]
    ) -> tuple[TodoProgressProjectionStepRecord, ...]:
        if not stage_rollout_ids:
            return ()
        with self._db.orm_session() as db:
            rows = (
                self._scope(
                    db.query(TodoProgressProjectionStepModel),
                    TodoProgressProjectionStepModel,
                )
                .filter(
                    TodoProgressProjectionStepModel.todo_id == todo_id,
                    TodoProgressProjectionStepModel.stage_rollout_id.in_(
                        stage_rollout_ids
                    ),
                )
                .order_by(
                    TodoProgressProjectionStepModel.stage_rollout_id,
                    TodoProgressProjectionStepModel.gmt_create,
                    TodoProgressProjectionStepModel.id,
                )
                .all()
            )
            return tuple(row.to_record() for row in rows)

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
        normalized = _validated_projection(
            progress_step_id=progress_step_id,
            todo_id=todo_id,
            stage_rollout_id=stage_rollout_id,
            stage_code=stage_code,
            status=status,
            title=title,
            detail=detail,
            occurred_at=occurred_at,
            model_version=model_version,
        )
        with self._transaction() as db:
            _require_valid_cursor_args(
                last_message_id=last_message_id,
                last_message_digest=last_message_digest,
                previous_summary=previous_summary,
                previous_ongoing=previous_ongoing,
                last_seen_at=last_seen_at,
            )
            step = self._get_step(db, progress_step_id=normalized["progress_step_id"])
            self._complete_previous_steps(
                db,
                todo_id=normalized["todo_id"],
                stage_rollout_id=normalized["stage_rollout_id"],
                current_progress_step_id=normalized["progress_step_id"],
            )
            if step is not None:
                step.stage_code = normalized["stage_code"]
                step.status = normalized["status"].value
                step.title = normalized["title"]
                step.detail = normalized["detail"]
                step.occurred_at = normalized["occurred_at"]
                step.model_version = normalized["model_version"]
            else:
                step = TodoProgressProjectionStepModel(
                    progress_step_id=normalized["progress_step_id"],
                    todo_id=normalized["todo_id"],
                    stage_rollout_id=normalized["stage_rollout_id"],
                    stage_code=normalized["stage_code"],
                    status=normalized["status"].value,
                    title=normalized["title"],
                    detail=normalized["detail"],
                    occurred_at=normalized["occurred_at"],
                    model_version=normalized["model_version"],
                    env=get_current_env(),
                    avernet_tenant=get_current_avernet_tenant(),
                )
                db.add(step)
            self._upsert_cursor(
                db,
                todo_id=normalized["todo_id"],
                stage_rollout_id=normalized["stage_rollout_id"],
                stage_code=normalized["stage_code"],
                last_message_id=last_message_id,
                last_message_digest=last_message_digest,
                previous_summary=previous_summary,
                previous_ongoing=previous_ongoing,
                last_seen_at=last_seen_at,
            )
            db.flush()
            db.refresh(step)
            return step.to_record()

    @classmethod
    def _get_step(cls, db, *, progress_step_id: str):
        return (
            cls._scope(
                db.query(TodoProgressProjectionStepModel),
                TodoProgressProjectionStepModel,
            )
            .filter(
                TodoProgressProjectionStepModel.progress_step_id == progress_step_id
            )
            .one_or_none()
        )

    @classmethod
    def _complete_previous_steps(
        cls,
        db,
        *,
        todo_id: str,
        stage_rollout_id: int,
        current_progress_step_id: str,
    ) -> None:
        cls._scope(
            db.query(TodoProgressProjectionStepModel),
            TodoProgressProjectionStepModel,
        ).filter(
            TodoProgressProjectionStepModel.todo_id == todo_id,
            TodoProgressProjectionStepModel.stage_rollout_id == stage_rollout_id,
            TodoProgressProjectionStepModel.progress_step_id
            != current_progress_step_id,
            TodoProgressProjectionStepModel.status
            != TodoProgressStageStatus.COMPLETED.value,
        ).update(
            {
                TodoProgressProjectionStepModel.status: TodoProgressStageStatus.COMPLETED.value
            },
            synchronize_session=False,
        )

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
        _require_valid_cursor_args(
            last_message_id=last_message_id,
            last_message_digest=last_message_digest,
            previous_summary=previous_summary,
            previous_ongoing=previous_ongoing,
            last_seen_at=last_seen_at,
        )
        with self._transaction() as db:
            row = self._upsert_cursor(
                db,
                todo_id=todo_id,
                stage_rollout_id=stage_rollout_id,
                stage_code=stage_code,
                last_message_id=last_message_id,
                last_message_digest=last_message_digest,
                previous_summary=previous_summary,
                previous_ongoing=previous_ongoing,
                last_seen_at=last_seen_at,
            )
            return row

    @classmethod
    def _upsert_cursor(
        cls,
        db,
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
        row = (
            cls._cursor_query(db, todo_id=todo_id, stage_rollout_id=stage_rollout_id)
            .with_for_update()
            .order_by(TodoProgressCursorModel.id)
            .one_or_none()
        )
        if row is None:
            row = TodoProgressCursorModel(
                todo_id=todo_id,
                stage_rollout_id=stage_rollout_id,
                stage_code=stage_code,
                last_message_id=last_message_id,
                last_message_digest=last_message_digest,
                previous_summary=previous_summary,
                previous_ongoing=previous_ongoing,
                last_seen_at=_storage_datetime(last_seen_at),
                env=get_current_env(),
                avernet_tenant=get_current_avernet_tenant(),
            )
            db.add(row)
        else:
            row.stage_code = stage_code
            row.last_message_id = last_message_id
            row.last_message_digest = last_message_digest
            row.previous_summary = previous_summary
            row.previous_ongoing = previous_ongoing
            row.last_seen_at = _storage_datetime(last_seen_at)
        db.flush()
        db.refresh(row)
        return row.to_record()


def _validated_projection(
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
) -> dict:
    values = {
        "progress_step_id": _required(progress_step_id, 128),
        "todo_id": _required(todo_id, 64),
        "stage_code": _required(stage_code, MAX_TODO_PROGRESS_STAGE_CODE_LENGTH),
        "title": _required(title, 200),
        "detail": _detail(detail),
        "occurred_at": _required(occurred_at, 64),
        "model_version": _required(model_version, 64),
    }
    if type(stage_rollout_id) is not int or stage_rollout_id <= 0:
        raise ValidationError("stage_rollout_id must be a positive integer")
    if not isinstance(status, TodoProgressStageStatus):
        raise ValidationError("unsupported Todo progress step status")
    return {**values, "stage_rollout_id": stage_rollout_id, "status": status}


def _require_valid_cursor_args(
    *,
    last_message_id: str,
    last_message_digest: str,
    previous_summary: str,
    previous_ongoing: str,
    last_seen_at: datetime,
) -> None:
    _required(last_message_id, 128)
    if not isinstance(last_message_digest, str) or len(last_message_digest) != 64:
        raise ValidationError("last_message_digest must be a SHA-256 digest")
    _detail(previous_summary)
    _detail(previous_ongoing)
    if not isinstance(last_seen_at, datetime):
        raise ValidationError("last_seen_at must be a datetime")
    if last_seen_at.tzinfo is None:
        raise ValidationError("last_seen_at must be timezone-aware")


def _required(value: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValidationError("value must be a string")
    normalized = value.strip()
    if not normalized:
        raise ValidationError("value must not be empty")
    if len(normalized) > maximum:
        raise ValidationError("value exceeds the maximum length")
    return normalized


def _detail(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError("value must be a string")
    if len(value) > 2_000:
        raise ValidationError("value exceeds the maximum length")
    return value


def _storage_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


__all__ = ["TodoProgressProjectionRepository"]
