"""Persistent CLI delivery intent shared by the worker and capability writes."""

from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from agentclaw.community.core.base import Base

SUPERSEDED_DELIVERY_ERROR = "cancelled: superseded CLI delivery"


class BotCliDelivery(Base):
    """Latest managed delivery intent for one package in a Bot runtime."""

    __tablename__ = "ac_bot_cli_delivery"
    __table_args__ = (
        UniqueConstraint("env", "bot_pk", "stage", "cli_code", name="uk_bot_cli_delivery"),
        Index("idx_bot_cli_delivery_pending", "env", "bot_pk", "stage", "status", "id"),
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    env = Column(String(50), nullable=False)
    bot_pk = Column(BigInteger, nullable=False)
    stage = Column(String(16), nullable=False)
    cli_code = Column(String(256), nullable=False)
    desired_action = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False)
    last_operation_id = Column(String(32))
    last_error = Column(Text)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    def mark_superseded(self) -> None:
        self.status = "cancelled"
        self.last_error = SUPERSEDED_DELIVERY_ERROR
