"""Persistent CLI delivery intent shared by the worker and capability writes."""

from collections.abc import Callable
from uuid import uuid4

from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from agentclaw.community.core.acli_clis.operations import OperationKind
from agentclaw.community.core.acli_clis.repository.models import AcliOperationModel
from agentclaw.community.core.base import Base
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.utils.env_utils import get_current_env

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


def cli_delivery_rows(session: Session, bot_pk: int, stage: str = PublishStage.DRAFT):
    return session.query(BotCliDelivery).filter_by(env=get_current_env(), bot_pk=bot_pk, stage=stage)


def enqueue_cli_delivery(
    session: Session, bot_pk: int, stage: str, code: str, action: str,
    row: BotCliDelivery | None,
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


def stage_cli_deliveries(
    session: Session, bot_pk: int, actions: tuple[tuple[str, str], ...],
    signal: Callable[[Session], None] | None, *, refresh: bool = False,
) -> dict[str, BotCliDelivery]:
    """Commit intent and worker notification under the capability mutation fence."""
    deliveries = {}
    for code, action in actions:
        row = cli_delivery_rows(session, bot_pk).filter_by(cli_code=code).one_or_none()
        if row is None or row.desired_action != action or row.status in {"failed", "cancelled"} or (
            refresh and row.status == "succeeded"
        ):
            row = enqueue_cli_delivery(session, bot_pk, PublishStage.DRAFT, code, action, row)
        deliveries[code] = row
    if signal is not None and any(row.status in {"pending", "running"} for row in deliveries.values()):
        signal(session)
    return deliveries
