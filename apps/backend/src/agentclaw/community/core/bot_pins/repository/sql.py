"""ORM repository for ``ac_bot_pin`` running on every DatabasePlugin profile."""

from __future__ import annotations

from injector import inject
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.bot_pins.errors import BotPinLimitExceededError
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.core.bot_pins.repository.models import BotPinModel
from agentclaw.community.core.bot_pins.repository.protocol import (
    BotPinRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


class BotPinRepository(BotPinRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db
        self._Pin = BotPinModel

    def _query(self, db, *, user_id: str, scope: str, env: str):
        return db.query(self._Pin).filter(
            self._Pin.user_id == user_id,
            self._Pin.scope == scope,
            self._Pin.env == env,
        )

    def list_pins(
        self, *, user_id: str, scope: str, env: str
    ) -> list[BotPinRecord]:
        with self._db.orm_session() as db:
            # Newest pin first (LIFO): sort_order is monotonically increasing
            # per (user, scope, env), so descending order puts the Bot pinned
            # last at the top of the list.
            rows = (
                self._query(db, user_id=user_id, scope=scope, env=env)
                .order_by(
                    self._Pin.sort_order.desc(),
                    self._Pin.id.desc(),
                )
                .all()
            )
            return [row.to_record() for row in rows]

    def set_pin(
        self,
        *,
        user_id: str,
        scope: str,
        bot_id: str,
        pinned: bool,
        env: str,
        max_pins: int,
    ) -> BotPinRecord | None:
        try:
            # One transaction for count + insert so two concurrent pins cannot
            # both observe "four rows" and land a sixth. The row/gap lock on
            # the (user, scope, env) prefix serialises writers of one list.
            with self._db.transactional_orm_session() as db:
                query = self._query(db, user_id=user_id, scope=scope, env=env)
                locked = query.with_for_update().all()
                existing = next(
                    (row for row in locked if row.bot_id == bot_id), None
                )
                if not pinned:
                    if existing is not None:
                        db.delete(existing)
                    return None
                if existing is not None:
                    return existing.to_record()
                if len(locked) >= max_pins:
                    raise BotPinLimitExceededError(scope, max_pins)
                current_max = (
                    max((row.sort_order for row in locked), default=0)
                )
                row = self._Pin(
                    user_id=user_id,
                    scope=scope,
                    bot_id=bot_id,
                    sort_order=int(current_max) + 1,
                    env=env,
                )
                db.add(row)
                db.flush()
                db.refresh(row)
                return row.to_record()
        except IntegrityError:
            # A concurrent request inserted the same (user, scope, bot) row.
            # The unique constraint makes the write idempotent: read it back.
            with self._db.orm_session() as db:
                existing = (
                    self._query(db, user_id=user_id, scope=scope, env=env)
                    .filter(self._Pin.bot_id == bot_id)
                    .one_or_none()
                )
                if existing is None:
                    raise
                return existing.to_record()
