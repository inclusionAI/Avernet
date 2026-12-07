"""Current bundle pointer for one Bot stage and platform."""

from sqlalchemy import CHAR, Column, DateTime, Index, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from agentclaw.community.core.base import Base
from agentclaw.community.plugin_api.models import (
    AutoIncrementBigInteger,
    UnsignedBigInteger,
)

CLI_BUNDLE_SCOPE_COLUMNS = ("avernet_tenant", "env", "bot_pk", "stage", "platform_key")


class BotCliBundle(Base):
    __tablename__ = "ac_bot_cli_bundle"
    __table_args__ = (
        UniqueConstraint(
            *CLI_BUNDLE_SCOPE_COLUMNS, name="uk_tenant_env_bot_stage_platform"
        ),
        Index("idx_bot_pk", "bot_pk"),
    )

    id = Column(AutoIncrementBigInteger, primary_key=True, autoincrement=True)
    avernet_tenant = Column(String(64), nullable=False, server_default="default")
    env = Column(String(32), nullable=False)
    bot_pk = Column(UnsignedBigInteger, nullable=False)
    stage = Column(String(32), nullable=False, server_default="DRAFT")
    platform_key = Column(String(64), nullable=False)
    bundle_sha256 = Column(CHAR(64), nullable=False)
    oss_key = Column(String(512), nullable=False)
    compression = Column(String(16), nullable=False, server_default="gzip")
    size_bytes = Column(UnsignedBigInteger, nullable=False, server_default="0")
    cli_codes_json = Column(Text, nullable=False)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
