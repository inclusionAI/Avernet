"""Persist per-package delivery and the operation ID returned to Direct callers."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from injector import inject
from sqlalchemy.orm import Session

from agentclaw.community.core.acli_clis.operations import AcliAction, OperationKind
from agentclaw.community.core.acli_clis.errors import CliDeliveryNotRetryableError, CliDeliverySupersededError
from agentclaw.community.core.acli_clis.repository.models import AcliOperationModel
from agentclaw.community.core.mcp.services.cli_defaults import default_cli_items
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import (
    require_locked_capability_bot,
)
from agentclaw.community.core.repository.capability_desired_state_types import CliSetScope
from agentclaw.community.core.repository.implementations.skill_center.cli_control_plane import cli_installations, read_default_cli_exclusions
from agentclaw.community.core.repository.implementations.skill_center.cli_delivery_model import (
    SUPERSEDED_DELIVERY_ERROR,
    BotCliDelivery,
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
        return session.query(BotCliDelivery).filter_by(env=get_current_env(), bot_pk=bot_pk, stage=stage)

    def list(self, *, bot_pk: int, stage: str) -> dict[str, CliDelivery]:
        with self._db.orm_session() as session:
            return {row.cli_code: CliDelivery.from_row(row) for row in self._query(session, bot_pk, stage)}

    def get(self, *, bot_pk: int, stage: str, code: str) -> CliDelivery | None:
        with self._db.orm_session() as session:
            row = self._query(session, bot_pk, stage).filter_by(cli_code=code).one_or_none()
            return CliDelivery.from_row(row) if row is not None else None

    @staticmethod
    def _desired_codes(session: Session, scope: CliSetScope, defaults: set[str]) -> set[str]:
        excluded = read_default_cli_exclusions(session, scope) if defaults else set()
        installed = cli_installations(session, bot_id=scope.bot_id, owner_id=scope.owner_id)
        return {row.cli_code for row in installed} | (defaults - excluded)

    def prepare(
        self, *, scope: CliSetScope, bot_pk: int, stage: str,
        actions: tuple[tuple[str, str], ...], signal: Callable[[Session], None], explicit: bool = False,
    ) -> dict[str, CliDelivery]:
        """Recheck desired state so concurrent post-projection callbacks cannot invert intent."""
        with self._locked(scope, bot_pk) as (session, bot):
            defaults = set(default_cli_items(bot.to_dict()))
            desired = self._desired_codes(session, scope, defaults)
            deliveries = {}
            for code, action in actions:
                if (code in desired) != (action == AcliAction.INSTALL):
                    continue
                row = self._query(session, bot_pk, stage).filter_by(cli_code=code).one_or_none()
                if row is None and action == AcliAction.UNINSTALL and not (explicit or code in defaults):
                    continue
                if row is None or row.desired_action != action or (
                    row.last_error == SUPERSEDED_DELIVERY_ERROR
                    or (explicit and row.status in {"failed", "cancelled"})
                ):
                    row = self._queue(session, bot_pk, stage, code, action, row)
                deliveries[code] = CliDelivery.from_row(row)
            if any(item.status in {"pending", "running"} for item in deliveries.values()):
                signal(session)
            return deliveries

    @staticmethod
    def _queue(
        session: Session, bot_pk: int, stage: str, code: str, action: str,
        row: BotCliDelivery | None = None,
    ) -> BotCliDelivery:
        operation_id = uuid4().hex
        if row is None:
            row = BotCliDelivery(env=get_current_env(), bot_pk=bot_pk, stage=stage, cli_code=code)
            session.add(row)
        row.desired_action = action
        row.status = "pending"
        row.last_operation_id = operation_id
        row.last_error = None
        session.add(AcliOperationModel(
            env=get_current_env(), operation_id=operation_id, task_id=0,
            kind=OperationKind.OPERATION, action=action, cli_code=code, bot_pk=bot_pk, stage=stage,
        ))
        return row

    def retry(
        self, *, scope: CliSetScope, bot_pk: int, stage: str, code: str, signal: Callable[[Session], None],
    ) -> CliDelivery:
        with self._locked(scope, bot_pk) as (session, bot):
            row = self._query(session, bot_pk, stage).filter_by(cli_code=code).one_or_none()
            if row is None or row.status not in {"failed", "cancelled"}:
                raise CliDeliveryNotRetryableError
            desired = self._desired_codes(session, scope, set(default_cli_items(bot.to_dict())))
            if row.last_error == SUPERSEDED_DELIVERY_ERROR or (
                (code in desired) != (row.desired_action == AcliAction.INSTALL)
            ):
                raise CliDeliverySupersededError
            delivery = self._queue(session, bot_pk, stage, code, row.desired_action, row)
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
            if row is None or bot.active_engine != scope.engine_type:
                return False
            desired = self._desired_codes(session, scope, set(default_cli_items(bot.to_dict())))
            if (code in desired) == (row.desired_action == AcliAction.INSTALL):
                return True
            # A successful projection may queue this action again before this
            # task settles. Retire the stale row under the same Bot lock.
            row.mark_superseded()
            return False

    def next_pending(self, *, bot_pk: int, stage: str) -> CliDelivery | None:
        with self._db.orm_session() as session:
            row = self._query(session, bot_pk, stage).filter_by(status="pending").order_by(
                BotCliDelivery.id,
            ).first()
            return CliDelivery.from_row(row) if row is not None else None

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
