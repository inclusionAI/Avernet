"""SQLAlchemy model for ``ac_bot_pin``."""

from __future__ import annotations

from sqlalchemy import Column, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from agentclaw.community.core.base import Base
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.plugin_api.models import AutoIncrementBigInteger
from agentclaw.community.utils.env_utils import get_current_env


class BotPinModel(Base):
    __tablename__ = "ac_bot_pin"

    id = Column(AutoIncrementBigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String(64), nullable=False)
    scope = Column(String(64), nullable=False)
    bot_id = Column(String(128), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    env = Column(String(20), nullable=False, default=get_current_env)
    gmt_created = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "scope",
            "bot_id",
            "env",
            name="uk_bot_pin_user_scope_bot_env",
        ),
        Index(
            "idx_bot_pin_user_scope_env_order",
            "user_id",
            "scope",
            "env",
            "sort_order",
        ),
    )

    def to_record(self) -> BotPinRecord:
        return BotPinRecord(
            id=self.id,
            user_id=self.user_id,
            scope=self.scope,
            bot_id=self.bot_id,
            sort_order=self.sort_order,
            env=self.env,
            gmt_created=self.gmt_created,
            gmt_modified=self.gmt_modified,
        )
