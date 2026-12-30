"""SQLAlchemy implementation of tenant-scoped Todo follower relations."""

from __future__ import annotations

from injector import inject
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoFollowerModel,
)
from agentclaw.community.core.repository.protocols.task.todo_followers import (
    TodoFollowerRepositoryProtocol,
)
from agentclaw.community.core.task.todos.follower_models import (
    TodoFollowerOrigin,
    TodoFollowerRecord,
    TodoFollowerStatus,
    TodoFollowerUpsertResult,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class TodoFollowerRepository(TodoFollowerRepositoryProtocol):
    """Persist follower rows under the current tenant/environment only."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def _transaction(self):
        transactional = getattr(self._db, "transactional_orm_session", None)
        return transactional() if transactional is not None else self._db.orm_session()

    @classmethod
    def _relation_query(cls, db, *, todo_id: str, user_id: str):
        return (
            db.query(TodoFollowerModel)
            .filter(
                TodoFollowerModel.avernet_tenant == get_current_avernet_tenant(),
                TodoFollowerModel.env == get_current_env(),
                TodoFollowerModel.todo_id == todo_id,
                TodoFollowerModel.user_id == user_id,
            )
            .with_for_update()
        )

    def follow(
        self,
        *,
        todo_id: str,
        user_id: str,
        user_name_snapshot: str,
        origin: TodoFollowerOrigin,
        created_by: str,
    ) -> TodoFollowerUpsertResult:
        with self._transaction() as db:
            existing = self._relation_query(
                db, todo_id=todo_id, user_id=user_id
            ).one_or_none()
            if existing is not None:
                if existing.status == TodoFollowerStatus.ACTIVE.value:
                    return TodoFollowerUpsertResult(existing.to_record(), created=False)
                existing.status = TodoFollowerStatus.ACTIVE.value
                existing.origin = origin.value
                existing.user_name_snapshot = user_name_snapshot
                existing.created_by = created_by
                db.flush()
                db.refresh(existing)
                return TodoFollowerUpsertResult(
                    existing.to_record(), created=False, restored=True
                )
            return self._insert(
                db,
                todo_id=todo_id,
                user_id=user_id,
                user_name_snapshot=user_name_snapshot,
                origin=origin,
                created_by=created_by,
            )

    def seed_follower(
        self,
        *,
        todo_id: str,
        user_id: str,
        user_name_snapshot: str,
        origin: TodoFollowerOrigin,
        created_by: str,
    ) -> TodoFollowerUpsertResult | None:
        with self._transaction() as db:
            existing = self._relation_query(
                db, todo_id=todo_id, user_id=user_id
            ).one_or_none()
            if existing is not None:
                return None
            return self._insert(
                db,
                todo_id=todo_id,
                user_id=user_id,
                user_name_snapshot=user_name_snapshot,
                origin=origin,
                created_by=created_by,
            )

    def _insert(
        self,
        db,
        *,
        todo_id: str,
        user_id: str,
        user_name_snapshot: str,
        origin: TodoFollowerOrigin,
        created_by: str,
    ) -> TodoFollowerUpsertResult:
        row = TodoFollowerModel(
            avernet_tenant=get_current_avernet_tenant(),
            env=get_current_env(),
            todo_id=todo_id,
            user_id=user_id,
            user_name_snapshot=user_name_snapshot,
            origin=origin.value,
            status=TodoFollowerStatus.ACTIVE.value,
            created_by=created_by,
        )
        nested = db.begin_nested()
        try:
            db.add(row)
            db.flush()
            nested.commit()
        except IntegrityError:
            nested.rollback()
            current = self._relation_query(
                db, todo_id=todo_id, user_id=user_id
            ).one_or_none()
            if current is None:
                raise
            return TodoFollowerUpsertResult(current.to_record(), created=False)
        db.refresh(row)
        return TodoFollowerUpsertResult(row.to_record(), created=True)

    def unfollow(self, *, todo_id: str, user_id: str) -> TodoFollowerRecord | None:
        with self._transaction() as db:
            existing = self._relation_query(
                db, todo_id=todo_id, user_id=user_id
            ).one_or_none()
            if existing is None:
                return None
            if existing.status != TodoFollowerStatus.CANCELED.value:
                existing.status = TodoFollowerStatus.CANCELED.value
                db.flush()
                db.refresh(existing)
            return existing.to_record()

    def get_follower(self, *, todo_id: str, user_id: str) -> TodoFollowerRecord | None:
        with self._db.orm_session() as db:
            row = (
                db.query(TodoFollowerModel)
                .filter(
                    TodoFollowerModel.avernet_tenant == get_current_avernet_tenant(),
                    TodoFollowerModel.env == get_current_env(),
                    TodoFollowerModel.todo_id == todo_id,
                    TodoFollowerModel.user_id == user_id,
                )
                .one_or_none()
            )
            return row.to_record() if row is not None else None

    def is_following(self, *, todo_id: str, user_id: str) -> bool:
        follower = self.get_follower(todo_id=todo_id, user_id=user_id)
        return follower is not None and follower.status is TodoFollowerStatus.ACTIVE

    def list_active_followers(self, *, todo_id: str) -> tuple[TodoFollowerRecord, ...]:
        with self._db.orm_session() as db:
            rows = (
                db.query(TodoFollowerModel)
                .filter(
                    TodoFollowerModel.avernet_tenant == get_current_avernet_tenant(),
                    TodoFollowerModel.env == get_current_env(),
                    TodoFollowerModel.todo_id == todo_id,
                    TodoFollowerModel.status == TodoFollowerStatus.ACTIVE.value,
                )
                .order_by(TodoFollowerModel.id.asc())
                .all()
            )
            return tuple(row.to_record() for row in rows)

    def count_active_followers(self, *, todo_id: str) -> int:
        with self._db.orm_session() as db:
            return (
                db.query(TodoFollowerModel)
                .filter(
                    TodoFollowerModel.avernet_tenant == get_current_avernet_tenant(),
                    TodoFollowerModel.env == get_current_env(),
                    TodoFollowerModel.todo_id == todo_id,
                    TodoFollowerModel.status == TodoFollowerStatus.ACTIVE.value,
                )
                .count()
            )


__all__ = ["TodoFollowerRepository"]
