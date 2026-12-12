"""Tenant-scoped persistence for Todo Product interactions."""

from __future__ import annotations

from datetime import datetime

from injector import inject
from sqlalchemy import and_, asc, not_, or_

from agentclaw.community.core.repository.protocols.task.todo_product_interactions import (
    TodoProductInteractionRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoModel,
    TodoProductInteractionModel,
)
from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.errors import (
    TodoNotFoundError,
    TodoProductInteractionInFlightError,
    TodoProductInteractionNotCancellableError,
    TodoProductInteractionTerminalTodoError,
    TodoProductInteractionTransitionError,
)
from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.product_interaction_models import (
    BLOCKING_PRODUCT_INTERACTION_STATES,
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


_TERMINAL_TODO_STATUSES = {
    TodoStatus.COMPLETED,
    TodoStatus.CANCELLED,
}


class TodoProductInteractionRepository(TodoProductInteractionRepositoryProtocol):
    """Serialize local interaction creation through the owning Todo row."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def _transaction(self):
        transactional = getattr(self._db, "transactional_orm_session", None)
        return transactional() if transactional is not None else self._db.orm_session()

    @classmethod
    def _scope(cls, query):
        return query.filter(
            TodoProductInteractionModel.env == get_current_env(),
            TodoProductInteractionModel.avernet_tenant == get_current_avernet_tenant(),
        )

    @classmethod
    def _interaction_query(cls, db, *, todo_id: str):
        return cls._scope(
            db.query(TodoProductInteractionModel).filter(
                TodoProductInteractionModel.todo_id == todo_id
            )
        )

    @classmethod
    def _require_interaction(
        cls, db, *, todo_id: str, interaction_id: str, lock: bool = False
    ) -> TodoProductInteractionModel:
        query = cls._interaction_query(db, todo_id=todo_id).filter(
            TodoProductInteractionModel.interaction_id == interaction_id
        )
        row = (query.with_for_update() if lock else query).one_or_none()
        if row is None:
            raise TodoNotFoundError("Product interaction not found")
        return row

    def create_interaction_single_flight(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        client_request_id: str,
        kind: TodoProductInteractionKind,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
        reply_to_interaction_id: str | None = None,
    ) -> TodoProductInteraction:
        with self._transaction() as db:
            self._lock_ready_todo(db, todo_id)
            existing = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(
                    TodoProductInteractionModel.client_request_id == client_request_id
                )
                .one_or_none()
            )
            if existing is not None:
                return existing.to_record()
            blocking = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(
                    TodoProductInteractionModel.interaction_kind
                    == TodoProductInteractionKind.HUMAN_MESSAGE.value,
                    TodoProductInteractionModel.delivery_state.in_(
                        state.value for state in BLOCKING_PRODUCT_INTERACTION_STATES
                    ),
                )
                .one_or_none()
            )
            if blocking is not None:
                raise TodoProductInteractionInFlightError(blocking.interaction_id)
            latest = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(
                    TodoProductInteractionModel.interaction_kind
                    == TodoProductInteractionKind.HUMAN_MESSAGE.value
                )
                .order_by(TodoProductInteractionModel.id.desc())
                .first()
            )
            if reply_to_interaction_id is not None and (
                latest is None or latest.interaction_id != reply_to_interaction_id
            ):
                raise ValidationError("reply target is not the latest interaction")
            row = self._model(
                interaction_id=interaction_id,
                client_request_id=client_request_id,
                todo_id=todo_id,
                kind=kind,
                actor_id=actor_id,
                actor_name=actor_name,
                message=message,
                product_collet_id=product_collet_id,
                target_interaction_id=reply_to_interaction_id,
            )
            db.add(row)
            db.flush()
            return row.to_record()

    def get_or_create_system_interaction(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        kind: TodoProductInteractionKind,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        if kind is not TodoProductInteractionKind.GATE_FAILURE:
            raise ValidationError("unsupported system interaction kind")
        with self._transaction() as db:
            self._lock_ready_todo(db, todo_id)
            existing = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(TodoProductInteractionModel.interaction_id == interaction_id)
                .one_or_none()
            )
            if existing is not None:
                return existing.to_record()
            row = self._model(
                interaction_id=interaction_id,
                client_request_id=interaction_id,
                todo_id=todo_id,
                kind=kind,
                actor_id=actor_id,
                actor_name=actor_name,
                message=message,
                product_collet_id=product_collet_id,
            )
            db.add(row)
            db.flush()
            return row.to_record()

    def request_cancel_and_create_stop(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        stop_interaction_id: str,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        with self._transaction() as db:
            self._lock_ready_todo(db, todo_id)
            existing = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(
                    TodoProductInteractionModel.interaction_id == stop_interaction_id
                )
                .one_or_none()
            )
            if existing is not None:
                return existing.to_record()
            target = self._require_interaction(
                db, todo_id=todo_id, interaction_id=interaction_id, lock=True
            )
            if target.delivery_state not in {
                TodoProductInteractionDeliveryState.SENDING.value,
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN.value,
                TodoProductInteractionDeliveryState.CANCEL_REQUESTED.value,
            }:
                raise TodoProductInteractionNotCancellableError(target.delivery_state)
            target.delivery_state = (
                TodoProductInteractionDeliveryState.CANCEL_REQUESTED.value
            )
            row = self._model(
                interaction_id=stop_interaction_id,
                client_request_id=stop_interaction_id,
                todo_id=todo_id,
                kind=TodoProductInteractionKind.STOP_REQUEST,
                actor_id=actor_id,
                actor_name=actor_name,
                message=message,
                product_collet_id=product_collet_id,
                target_interaction_id=interaction_id,
            )
            db.add(row)
            db.flush()
            return row.to_record()

    def get_or_create_todo_stop_request(
        self,
        *,
        todo_id: str,
        interaction_id: str,
        actor_id: str,
        actor_name: str,
        message: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        if type(product_collet_id) is not int or product_collet_id <= 0:
            raise ValidationError("product_collet_id must be a positive integer")
        with self._transaction() as db:
            existing = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(TodoProductInteractionModel.interaction_id == interaction_id)
                .one_or_none()
            )
            if existing is not None:
                return existing.to_record()
            todo = (
                db.query(TodoModel)
                .filter(
                    TodoModel.todo_id == todo_id,
                    TodoModel.env == get_current_env(),
                    TodoModel.avernet_tenant == get_current_avernet_tenant(),
                )
                .one_or_none()
            )
            if todo is None:
                raise TodoNotFoundError(f"Todo {todo_id} not found")
            status = TodoStatus(todo.status)
            if status is TodoStatus.COMPLETED:
                raise TodoProductInteractionTerminalTodoError(status.value)
            if todo.product_collet_id != product_collet_id:
                raise ValidationError(
                    "Todo Product Collet binding does not match the stop request"
                )
            row = self._model(
                interaction_id=interaction_id,
                client_request_id=interaction_id,
                todo_id=todo_id,
                kind=TodoProductInteractionKind.STOP_REQUEST,
                actor_id=actor_id,
                actor_name=actor_name,
                message=message,
                product_collet_id=product_collet_id,
            )
            db.add(row)
            db.flush()
            return row.to_record()

    def get_interaction(
        self, *, todo_id: str, interaction_id: str
    ) -> TodoProductInteraction:
        with self._db.orm_session() as db:
            return self._require_interaction(
                db, todo_id=todo_id, interaction_id=interaction_id
            ).to_record()

    def list_interactions(
        self, *, todo_id: str, page: int, page_size: int
    ) -> tuple[TodoProductInteraction, ...]:
        if page <= 0 or page_size <= 0 or page_size > 100:
            raise ValueError("invalid Product interaction pagination")
        with self._db.orm_session() as db:
            rows = (
                self._interaction_query(db, todo_id=todo_id)
                .order_by(
                    asc(TodoProductInteractionModel.gmt_create),
                    asc(TodoProductInteractionModel.id),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def list_all_interactions(
        self, *, todo_id: str
    ) -> tuple[TodoProductInteraction, ...]:
        with self._db.orm_session() as db:
            rows = (
                self._interaction_query(db, todo_id=todo_id)
                .order_by(
                    asc(TodoProductInteractionModel.gmt_create),
                    asc(TodoProductInteractionModel.id),
                )
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def list_gate_failure_interactions(
        self, *, limit: int
    ) -> tuple[TodoProductInteraction, ...]:
        if limit <= 0:
            raise ValueError("gate failure delivery limit must be positive")
        with self._db.orm_session() as db:
            rows = (
                self._scope(db.query(TodoProductInteractionModel))
                .filter(
                    TodoProductInteractionModel.interaction_kind
                    == TodoProductInteractionKind.GATE_FAILURE.value,
                    TodoProductInteractionModel.delivery_state
                    == TodoProductInteractionDeliveryState.SENDING.value,
                    TodoProductInteractionModel.attempt_count == 0,
                )
                .order_by(asc(TodoProductInteractionModel.id))
                .limit(limit)
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def list_stale_interactions(
        self,
        *,
        now: datetime,
        unclaimed_before: datetime,
        limit: int,
    ) -> tuple[TodoProductInteraction, ...]:
        if limit <= 0:
            raise ValueError("interaction watchdog limit must be positive")
        with self._db.orm_session() as db:
            rows = (
                self._scope(db.query(TodoProductInteractionModel))
                .filter(
                    TodoProductInteractionModel.interaction_kind
                    != TodoProductInteractionKind.GATE_FAILURE.value,
                    TodoProductInteractionModel.delivery_state.in_(
                        (
                            TodoProductInteractionDeliveryState.SENDING.value,
                            TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN.value,
                            TodoProductInteractionDeliveryState.CANCEL_REQUESTED.value,
                        )
                    ),
                    not_(
                        and_(
                            TodoProductInteractionModel.interaction_kind
                            == TodoProductInteractionKind.STOP_REQUEST.value,
                            TodoProductInteractionModel.target_interaction_id.is_(None),
                        )
                    ),
                    or_(
                        TodoProductInteractionModel.delivery_deadline_at <= now,
                        and_(
                            TodoProductInteractionModel.delivery_deadline_at.is_(None),
                            TodoProductInteractionModel.gmt_create <= unclaimed_before,
                        ),
                    ),
                )
                .order_by(asc(TodoProductInteractionModel.id))
                .limit(limit)
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def list_todo_stop_requests(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> tuple[TodoProductInteraction, ...]:
        if limit <= 0:
            raise ValueError("Todo shutdown limit must be positive")
        with self._db.orm_session() as db:
            rows = (
                self._scope(db.query(TodoProductInteractionModel))
                .filter(
                    TodoProductInteractionModel.interaction_kind
                    == TodoProductInteractionKind.STOP_REQUEST.value,
                    TodoProductInteractionModel.target_interaction_id.is_(None),
                    TodoProductInteractionModel.delivery_state.in_(
                        (
                            TodoProductInteractionDeliveryState.SENDING.value,
                            TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN.value,
                        )
                    ),
                    or_(
                        TodoProductInteractionModel.next_retry_at.is_(None),
                        TodoProductInteractionModel.next_retry_at <= now,
                    ),
                )
                .order_by(asc(TodoProductInteractionModel.id))
                .limit(limit)
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def claim_interaction_execution(
        self,
        *,
        interaction_id: str,
        now: datetime,
        delivery_deadline_at: datetime,
    ) -> TodoProductInteraction | None:
        with self._transaction() as db:
            row = self._require_scoped_by_id(db, interaction_id, lock=True)
            if (
                row.delivery_state != TodoProductInteractionDeliveryState.SENDING.value
                or row.attempt_count != 0
            ):
                return None
            row.attempt_count = 1
            row.last_attempt_at = now
            row.delivery_deadline_at = delivery_deadline_at
            row.next_retry_at = None
            row.failure_code = None
            db.flush()
            return row.to_record()

    def begin_delivery_attempt(
        self,
        *,
        interaction_id: str,
        now: datetime,
        delivery_deadline_at: datetime,
        lease_until: datetime,
    ) -> TodoProductInteraction:
        with self._transaction() as db:
            row = self._require_scoped_by_id(db, interaction_id, lock=True)
            current = TodoProductInteractionDeliveryState(row.delivery_state)
            if current not in {
                TodoProductInteractionDeliveryState.SENDING,
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            }:
                raise TodoProductInteractionTransitionError(current.value, "sending")
            row.delivery_state = TodoProductInteractionDeliveryState.SENDING.value
            row.attempt_count += 1
            row.last_attempt_at = now
            if row.delivery_deadline_at is None:
                row.delivery_deadline_at = delivery_deadline_at
            row.next_retry_at = lease_until
            db.flush()
            return row.to_record()

    def schedule_retry(
        self,
        *,
        interaction_id: str,
        failure_code: str,
        next_retry_at: datetime,
    ) -> TodoProductInteraction:
        with self._transaction() as db:
            row = self._require_scoped_by_id(db, interaction_id, lock=True)
            current = TodoProductInteractionDeliveryState(row.delivery_state)
            if current not in {
                TodoProductInteractionDeliveryState.SENDING,
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            }:
                raise TodoProductInteractionTransitionError(
                    current.value, "delivery_unknown"
                )
            row.delivery_state = (
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN.value
            )
            row.failure_code = failure_code
            row.next_retry_at = next_retry_at
            db.flush()
            return row.to_record()

    def get_blocking_interaction(
        self, *, todo_id: str
    ) -> TodoProductInteraction | None:
        with self._db.orm_session() as db:
            row = (
                self._interaction_query(db, todo_id=todo_id)
                .filter(
                    TodoProductInteractionModel.interaction_kind
                    == TodoProductInteractionKind.HUMAN_MESSAGE.value,
                    TodoProductInteractionModel.delivery_state.in_(
                        state.value for state in BLOCKING_PRODUCT_INTERACTION_STATES
                    ),
                )
                .order_by(asc(TodoProductInteractionModel.id))
                .one_or_none()
            )
            return row.to_record() if row is not None else None

    def save_rollout_fence(
        self,
        *,
        interaction_id: str,
        collet_rollout_id: int,
        expected_revision: int,
    ) -> TodoProductInteraction:
        with self._transaction() as db:
            row = (
                db.query(TodoProductInteractionModel)
                .filter(
                    TodoProductInteractionModel.interaction_id == interaction_id,
                    TodoProductInteractionModel.env == get_current_env(),
                    TodoProductInteractionModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .one_or_none()
            )
            if row is None:
                raise TodoNotFoundError("Product interaction not found")
            row.collet_rollout_id = collet_rollout_id
            row.expected_revision = expected_revision
            db.flush()
            return row.to_record()

    def mark_delivery_unknown(
        self, *, interaction_id: str, failure_code: str
    ) -> TodoProductInteraction:
        return self._transition(
            interaction_id,
            TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            {
                TodoProductInteractionDeliveryState.SENDING,
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
                TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
            },
            failure_code=failure_code,
        )

    def complete_interaction(
        self,
        *,
        interaction_id: str,
        response_type: str,
        response_message: str,
    ) -> TodoProductInteraction:
        allowed = {
            TodoProductInteractionDeliveryState.SENDING,
            TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
        }
        with self._transaction() as db:
            row = (
                db.query(TodoProductInteractionModel)
                .filter(
                    TodoProductInteractionModel.interaction_id == interaction_id,
                    TodoProductInteractionModel.env == get_current_env(),
                    TodoProductInteractionModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .one_or_none()
            )
            if row is None:
                raise TodoNotFoundError("Product interaction not found")
            current = TodoProductInteractionDeliveryState(row.delivery_state)
            if current not in allowed:
                raise TodoProductInteractionTransitionError(current.value, "succeeded")
            row.delivery_state = TodoProductInteractionDeliveryState.SUCCEEDED.value
            row.response_type = response_type
            row.response_message = response_message
            row.failure_code = None
            row.next_retry_at = None
            db.flush()
            return row.to_record()

    def fail_interaction(
        self,
        *,
        interaction_id: str,
        failure_code: str,
        response_type: str | None = None,
        response_message: str | None = None,
    ) -> TodoProductInteraction:
        return self._transition(
            interaction_id,
            TodoProductInteractionDeliveryState.FAILED,
            {
                TodoProductInteractionDeliveryState.SENDING,
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
                TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
            },
            failure_code=failure_code,
            response_type=response_type,
            response_message=response_message,
        )

    def mark_cancelled(
        self, *, todo_id: str, interaction_id: str
    ) -> TodoProductInteraction:
        return self._transition(
            interaction_id,
            TodoProductInteractionDeliveryState.CANCELLED,
            {
                TodoProductInteractionDeliveryState.SENDING,
                TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
                TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
            },
        )

    def _transition(
        self,
        interaction_id: str,
        new_state: TodoProductInteractionDeliveryState,
        allowed: set[TodoProductInteractionDeliveryState],
        *,
        failure_code: str | None = None,
        response_type: str | None = None,
        response_message: str | None = None,
    ) -> TodoProductInteraction:
        with self._transaction() as db:
            row = (
                db.query(TodoProductInteractionModel)
                .filter(
                    TodoProductInteractionModel.interaction_id == interaction_id,
                    TodoProductInteractionModel.env == get_current_env(),
                    TodoProductInteractionModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .one_or_none()
            )
            if row is None:
                raise TodoNotFoundError("Product interaction not found")
            current = TodoProductInteractionDeliveryState(row.delivery_state)
            if current not in allowed:
                raise TodoProductInteractionTransitionError(current, new_state)
            row.delivery_state = new_state.value
            row.next_retry_at = None
            if failure_code is not None:
                row.failure_code = failure_code
            if response_type is not None:
                row.response_type = response_type
                row.response_message = response_message or ""
            db.flush()
            return row.to_record()

    def _lock_ready_todo(self, db, todo_id: str) -> TodoModel:
        row = (
            db.query(TodoModel)
            .filter(
                TodoModel.todo_id == todo_id,
                TodoModel.env == get_current_env(),
                TodoModel.avernet_tenant == get_current_avernet_tenant(),
            )
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            raise TodoNotFoundError(f"Todo {todo_id} not found")
        if TodoStatus(row.status) in _TERMINAL_TODO_STATUSES:
            raise TodoProductInteractionTerminalTodoError(row.status)
        return row

    @staticmethod
    def _model(
        *,
        interaction_id: str,
        client_request_id: str,
        todo_id: str,
        kind: TodoProductInteractionKind,
        actor_id: str,
        actor_name: str | None,
        message: str,
        product_collet_id: int,
        target_interaction_id: str | None = None,
    ) -> TodoProductInteractionModel:
        return TodoProductInteractionModel(
            interaction_id=interaction_id,
            client_request_id=client_request_id,
            todo_id=todo_id,
            interaction_kind=kind.value,
            target_interaction_id=target_interaction_id,
            product_collet_id=product_collet_id,
            actor_id=actor_id,
            actor_name=actor_name,
            request_message=message,
            delivery_state=TodoProductInteractionDeliveryState.SENDING.value,
            env=get_current_env(),
            avernet_tenant=get_current_avernet_tenant(),
        )

    @staticmethod
    def _require_scoped_by_id(
        db, interaction_id: str, *, lock: bool = False
    ) -> TodoProductInteractionModel:
        query = db.query(TodoProductInteractionModel).filter(
            TodoProductInteractionModel.interaction_id == interaction_id,
            TodoProductInteractionModel.env == get_current_env(),
            TodoProductInteractionModel.avernet_tenant == get_current_avernet_tenant(),
        )
        row = (query.with_for_update() if lock else query).one_or_none()
        if row is None:
            raise TodoNotFoundError("Product interaction not found")
        return row
