"""Conditional updates for keyed, not-yet-due queue timers."""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext

from sqlalchemy import case, func
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.core.task_queue.types import TaskRecord, TaskStatus


def retime_pending_timer(
    model: type[TaskQueueModel], orm_session: Callable[[], AbstractContextManager[Session]],
    now_plus: Callable[[Session, float], ColumnElement], *, session: Session | None,
    env: str, app: str, task_type: str, idempotency_key: str,
    delay_seconds: int, deadline_seconds: int, matches: Callable[[TaskRecord], bool],
) -> bool:
    with (nullcontext(session) if session is not None else orm_session()) as db:
        run_at = now_plus(db, delay_seconds)
        deadline = now_plus(db, deadline_seconds)
        m = model
        timer = db.query(m).filter(
            m.env == env, m.app == app, m.task_type == task_type,
            m.active_idempotency_key == idempotency_key, m.status == TaskStatus.PENDING.value,
            m.attempts == 0, m.claimed_by.is_(None), m.run_at > func.now(), m.deadline_at > func.now(),
        )
        if delay_seconds:
            timer = timer.filter(m.run_at < run_at)
        row = timer.one_or_none()
        if row is None or not matches(row.to_record()):
            return False
        # Repeat eligibility in the UPDATE; a claim, expedite or key reuse
        # between our read and this write must not move a different timer.
        return timer.filter(m.id == row.id).update({
            m.run_at: run_at,
            m.deadline_at: case((m.deadline_at < deadline, deadline), else_=m.deadline_at),
        }, synchronize_session=False) == 1
