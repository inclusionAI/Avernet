"""Tenant-scoped persistence and aggregation for Todo usage PV/UV facts."""

from __future__ import annotations

from injector import inject
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoUsageEventModel,
)
from agentclaw.community.core.repository.protocols.task.todo_usage_stats import (
    TodoUsageStatsRepositoryProtocol,
)
from agentclaw.community.core.task.todos.usage_stats_models import (
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventRecord,
    TodoUsageEventWrite,
    TodoUsageQuery,
    TodoUsageQueryResult,
    TodoUsageStat,
    canonicalize_usage_dimensions,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


_DIMENSION_COLUMNS = {
    TodoUsageDimension.DATE: TodoUsageEventModel.event_date,
    TodoUsageDimension.ACTION: TodoUsageEventModel.action_type,
    TodoUsageDimension.SPACE: TodoUsageEventModel.space_id,
    TodoUsageDimension.TODO: TodoUsageEventModel.todo_id,
}


class TodoUsageStatsRepository(TodoUsageStatsRepositoryProtocol):
    """Append-only event rows plus SQL aggregation under the current tenant."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def _transaction(self):
        transactional = getattr(self._db, "transactional_orm_session", None)
        return transactional() if transactional is not None else self._db.orm_session()

    @classmethod
    def _scope(cls, query):
        return query.filter(
            TodoUsageEventModel.env == get_current_env(),
            TodoUsageEventModel.avernet_tenant == get_current_avernet_tenant(),
        )

    @classmethod
    def _filtered(cls, query, *, query_spec: TodoUsageQuery):
        query = cls._scope(query).filter(
            TodoUsageEventModel.event_date >= query_spec.date_from,
            TodoUsageEventModel.event_date <= query_spec.date_to,
        )
        if query_spec.action is not None:
            query = query.filter(TodoUsageEventModel.action_type == query_spec.action.value)
        if query_spec.space_id is not None:
            query = query.filter(TodoUsageEventModel.space_id == query_spec.space_id)
        if query_spec.todo_id is not None:
            query = query.filter(TodoUsageEventModel.todo_id == query_spec.todo_id)
        return query

    @classmethod
    def _find_existing(
        cls, db, *, client_event_id: str | None, event_id: str
    ) -> TodoUsageEventModel | None:
        query = cls._scope(db.query(TodoUsageEventModel))
        if client_event_id is not None:
            query = query.filter(TodoUsageEventModel.client_event_id == client_event_id)
        else:
            query = query.filter(TodoUsageEventModel.event_id == event_id)
        return query.one_or_none()

    def add_event(self, *, event: TodoUsageEventWrite) -> TodoUsageEventRecord:
        if event.client_event_id is not None:
            with self._db.orm_session() as db:
                existing = self._find_existing(
                    db,
                    client_event_id=event.client_event_id,
                    event_id=event.event_id,
                )
                if existing is not None:
                    return existing.to_record()
        try:
            with self._transaction() as db:
                row = TodoUsageEventModel(
                    event_id=event.event_id,
                    client_event_id=event.client_event_id,
                    event_date=event.event_date,
                    action_type=event.action.value,
                    space_id=event.space_id,
                    todo_id=event.todo_id,
                    user_id=event.user_id,
                )
                db.add(row)
                db.flush()
                return row.to_record()
        except IntegrityError:
            # A concurrent retry can lose the unique race. Re-read the winning
            # row so the client still observes exactly one PV for that action.
            with self._db.orm_session() as db:
                existing = self._find_existing(
                    db,
                    client_event_id=event.client_event_id,
                    event_id=event.event_id,
                )
                if existing is None:
                    raise
                return existing.to_record()

    def aggregate(self, *, query: TodoUsageQuery) -> TodoUsageQueryResult:
        # Canonical order is the single contract shared with _stat_from_row:
        # SQL columns and row decoding must never depend on caller argument order.
        dimensions = canonicalize_usage_dimensions(query.dimensions)
        columns = [_DIMENSION_COLUMNS[dimension] for dimension in dimensions]
        pv_column = func.count(TodoUsageEventModel.id)
        uv_column = func.count(func.distinct(TodoUsageEventModel.user_id))
        with self._db.orm_session() as db:
            totals_row = self._filtered(
                db.query(pv_column, uv_column), query_spec=query
            ).one()
            if columns:
                rows = (
                    self._filtered(
                        db.query(*columns, pv_column, uv_column),
                        query_spec=query,
                    )
                    .group_by(*columns)
                    .order_by(*columns)
                    .all()
                )
            else:
                rows = [tuple(totals_row)]
        buckets = tuple(
            self._stat_from_row(row, dimensions=dimensions) for row in rows
        )
        return TodoUsageQueryResult(
            buckets=buckets,
            total_pv=int(totals_row[0] or 0),
            total_uv=int(totals_row[1] or 0),
        )

    @staticmethod
    def _stat_from_row(row, *, dimensions: tuple[TodoUsageDimension, ...]) -> TodoUsageStat:
        values = tuple(row)
        index = 0
        event_date = None
        action = None
        space_id = None
        todo_id = None
        if TodoUsageDimension.DATE in dimensions:
            event_date = values[index]
            index += 1
        if TodoUsageDimension.ACTION in dimensions:
            action = TodoUsageAction(values[index])
            index += 1
        if TodoUsageDimension.SPACE in dimensions:
            space_id = values[index]
            index += 1
        if TodoUsageDimension.TODO in dimensions:
            todo_id = values[index]
            index += 1
        return TodoUsageStat(
            pv=int(values[index] or 0),
            uv=int(values[index + 1] or 0),
            event_date=event_date,
            action=action,
            space_id=space_id,
            todo_id=todo_id,
        )


__all__ = ["TodoUsageStatsRepository"]
