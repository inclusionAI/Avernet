"""Persist per-package delivery and the operation ID returned to Direct callers."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from injector import inject
from sqlalchemy.orm import Session

from agentclaw.community.core.acli_clis.operations import AcliAction
from agentclaw.community.core.acli_clis.errors import CliDeliveryNotRetryableError, CliDeliverySupersededError
from agentclaw.community.core.acli_clis.repository.models import AcliOperationModel
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import (
    require_locked_capability_bot,
)
from agentclaw.community.core.repository.capability_desired_state_types import CliSetScope
from agentclaw.community.core.repository.implementations.skill_center.cli_delivery_model import (
    SUPERSEDED_DELIVERY_ERROR,
    BotCliDelivery,
    cli_delivery_rows,
    enqueue_cli_delivery,
)
from agentclaw.community.core.task_queue.types import TaskRecord, TaskStatus
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.env_utils import get_current_env


@dataclass(frozen=True, slots=True)
class CliDelivery:
    cli_code: str
    action: AcliAction
    status: str
    operation_id: str
    last_error: str | None

    @classmethod
    def from_row(cls, row: BotCliDelivery) -> CliDelivery:
        return cls(
            row.cli_code, AcliAction(row.desired_action), row.status,
            row.last_operation_id, row.last_error,
        )


class CliDeliveryRepository:
    @inject
    def __init__(self, db: DatabasePlugin):
        self._db = db

    @contextmanager
    def _locked(self, scope: CliSetScope, bot_pk: int):
        with self._db.transactional_orm_session() as session:
            bot = require_locked_capability_bot(session, bot_id=scope.bot_id, entity_id=scope.owner_id)
            if int(bot.id) != bot_pk:
                raise CliDeliverySupersededError
            yield session, bot

    @staticmethod
    def _query(session, bot_pk: int, stage: str):
        return cli_delivery_rows(session, bot_pk, stage)

    def list(self, *, bot_pk: int, stage: str) -> dict[str, CliDelivery]:
        with self._db.orm_session() as session:
            return {row.cli_code: CliDelivery.from_row(row) for row in self._query(session, bot_pk, stage)}

    def has_in_flight(self, bot_pk: int) -> bool:
        with self._db.orm_session() as session:
            return session.query(BotCliDelivery.id).filter(
                BotCliDelivery.env == get_current_env(),
                BotCliDelivery.bot_pk == bot_pk,
                BotCliDelivery.status.in_(("pending", "running")),
            ).first() is not None

    def get(self, *, bot_pk: int, stage: str, code: str) -> CliDelivery | None:
        with self._db.orm_session() as session:
            row = self._query(session, bot_pk, stage).filter_by(cli_code=code).one_or_none()
            return CliDelivery.from_row(row) if row is not None else None

    def retry(
        self, *, scope: CliSetScope, bot_pk: int, stage: str, code: str, signal: Callable[[Session], None],
    ) -> CliDelivery:
        with self._locked(scope, bot_pk) as (session, bot):
            row = self._query(session, bot_pk, stage).filter_by(cli_code=code).one_or_none()
            if row is None or row.status not in {"failed", "cancelled"}:
                raise CliDeliveryNotRetryableError
            if row.last_error == SUPERSEDED_DELIVERY_ERROR or bot.active_engine != scope.engine_type:
                raise CliDeliverySupersededError
            delivery = enqueue_cli_delivery(session, bot_pk, stage, code, row.desired_action, row)
            signal(session)
            return CliDelivery.from_row(delivery)

    def validate_submission(
        self, *, scope: CliSetScope, bot_pk: int, stage: str, code: str, operation_id: str,
    ) -> bool:
        """Cancel a running intent if committed desired state has superseded it."""
        with self._locked(scope, bot_pk) as (session, bot):
            row = self._query(session, bot_pk, stage).filter_by(
                cli_code=code, last_operation_id=operation_id, status="running",
            ).one_or_none()
            return row is not None and bot.active_engine == scope.engine_type

    def next_pending(self, *, bot_pk: int, stage: str) -> CliDelivery | None:
        with self._db.orm_session() as session:
            row = self._query(session, bot_pk, stage).filter_by(status="pending").order_by(
                BotCliDelivery.id,
            ).first()
            return CliDelivery.from_row(row) if row is not None else None

    def is_task_bound(self, *, bot_pk: int, stage: str, task: TaskRecord) -> bool:
        """Lock-free check whether ``task`` is already bound and no longer pending."""
        operation_id = str((task.payload or {})["operation_id"])
        with self._db.orm_session() as session:
            task_id = session.query(AcliOperationModel.task_id).filter_by(
                env=get_current_env(), operation_id=operation_id, bot_pk=bot_pk,
            ).scalar()
            if task_id != task.id:
                return False
            status = self._query(session, bot_pk, stage).filter_by(
                last_operation_id=operation_id,
            ).with_entities(BotCliDelivery.status).scalar()
            return status != "pending"

    def bind_task(self, *, scope: CliSetScope, bot_pk: int, stage: str, task: TaskRecord) -> None:
        operation_id = str((task.payload or {})["operation_id"])
        with self._locked(scope, bot_pk) as (session, _):
            operation = session.query(AcliOperationModel).filter_by(
                env=get_current_env(), operation_id=operation_id, bot_pk=bot_pk,
            ).one()
            operation.task_id = task.id
            row = self._query(session, bot_pk, stage).filter_by(last_operation_id=operation_id).one_or_none()
            if row is not None and row.status == "pending":
                row.status = "running"

    def settle(self, *, scope: CliSetScope, bot_pk: int, stage: str, task: TaskRecord) -> None:
        operation_id = str((task.payload or {})["operation_id"])
        with self._locked(scope, bot_pk) as (session, _):
            row = self._query(session, bot_pk, stage).filter_by(last_operation_id=operation_id).one_or_none()
            if row is None or row.status not in {"pending", "running"}:
                return
            if task.status == TaskStatus.SUCCEEDED:
                if row.desired_action == AcliAction.UNINSTALL:
                    session.delete(row)
                else:
                    row.status = "succeeded"
            elif (task.last_error or "").startswith("cancelled:"):
                row.status = "cancelled"
                row.last_error = task.last_error
            else:
                row.status = "failed"
                row.last_error = task.last_error or "CLI operation timed out"

    def cancel(self, *, scope: CliSetScope, bot_pk: int, stage: str, operation_id: str) -> None:
        with self._locked(scope, bot_pk) as (session, _):
            row = self._query(session, bot_pk, stage).filter_by(
                last_operation_id=operation_id, status="running",
            ).one_or_none()
            if row is not None:
                row.status = "cancelled"
                row.last_error = None

    def cancel_pending(
        self, *, scope: CliSetScope, bot_pk: int, stage: str, code: str, action: AcliAction,
    ) -> CliDelivery | None:
        with self._locked(scope, bot_pk) as (session, _):
            row = self._query(session, bot_pk, stage).filter_by(
                cli_code=code, desired_action=action.value, status="pending",
            ).one_or_none()
            if row is None:
                return None
            row.status = "cancelled"
            row.last_error = None
            return CliDelivery.from_row(row)
