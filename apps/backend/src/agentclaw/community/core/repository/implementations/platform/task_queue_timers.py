"""Conditional updates for keyed, not-yet-due queue timers."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from sqlalchemy import case, func
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.core.task_queue.types import TaskRecord, TaskStatus


class TimerCommands:
    """Keyed timer operations mixed into ``TaskQueueRepository``."""

    def find_active_by_idempotency_key(
        self,
        *,
        task_type: str,
        idempotency_key: str,
        env: str,
        app: str,
    ) -> TaskRecord | None:
        """Return only the live holder of this key (no audit scan)."""
        return self._find_active_by_key(
            env=env,
            app=app,
            task_type=task_type,
            idempotency_key=idempotency_key,
        )

    def retime_pending_timer(
        self,
        *,
        task_type: str,
        idempotency_key: str,
        env: str,
        app: str,
        delay_seconds: int,
        deadline_seconds: int,
        matches: Callable[[TaskRecord], bool],
        business_ext: dict[str, Any] | None = None,
    ) -> bool:
        from .task_queue import _validate_idempotency_key, _validate_keyed_task_type

        _validate_idempotency_key(idempotency_key)
        _validate_keyed_task_type(task_type)
        return retime_pending_timer(
            self.Model,
            self._db.orm_session,
            self._now_plus,
            env=env,
            app=app,
            task_type=task_type,
            idempotency_key=idempotency_key,
            delay_seconds=delay_seconds,
            deadline_seconds=deadline_seconds,
            matches=matches,
            business_ext=business_ext,
        )


def retime_pending_timer(
    model: type[TaskQueueModel],
    orm_session: Callable[[], AbstractContextManager[Session]],
    now_plus: Callable[[Session, float], ColumnElement],
    *,
    env: str,
    app: str,
    task_type: str,
    idempotency_key: str,
    delay_seconds: int,
    deadline_seconds: int,
    matches: Callable[[TaskRecord], bool],
    business_ext: dict[str, Any] | None = None,
) -> bool:
    """Move one keyed, unclaimed, not-yet-due timer in place.

    ``delay_seconds`` is relative to now and may move the timer earlier or
    later; ``deadline_seconds`` is the give-up horizon relative to now and only
    ever extends the existing deadline. The row is re-read under the same
    predicate in the UPDATE, so a worker that claims it between the SELECT and
    the UPDATE wins and this call reports ``False``.
    """
    if delay_seconds < 0 or deadline_seconds <= delay_seconds:
        raise ValueError("timer deadline must outlast its non-negative delay")
    with orm_session() as db:
        run_at = now_plus(db, delay_seconds)
        deadline = now_plus(db, deadline_seconds)
        timer = (
            db.query(model)
            .filter(
                model.env == env,
                model.app == app,
                model.task_type == task_type,
                model.active_idempotency_key == idempotency_key,
                model.status == TaskStatus.PENDING.value,
                model.attempts == 0,
                model.claimed_by.is_(None),
                model.run_at > func.now(),
                model.deadline_at > func.now(),
            )
        )
        row = timer.one_or_none()
        if row is None or not matches(row.to_record()):
            return False
        values = {
            model.run_at: run_at,
            model.deadline_at: case(
                (model.deadline_at < deadline, deadline),
                else_=model.deadline_at,
            ),
        }
        if business_ext is not None:
            values[model.business_ext] = json.dumps(
                business_ext, ensure_ascii=False
            )
        return timer.filter(model.id == row.id).update(
            values, synchronize_session=False
        ) == 1
