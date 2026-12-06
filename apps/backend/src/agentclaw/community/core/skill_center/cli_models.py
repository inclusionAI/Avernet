"""Managed CLI desired state and its independent per-package delivery state."""

from sqlalchemy import BigInteger, Column, DateTime, Integer, String, Text, UniqueConstraint, func

from agentclaw.community.core.base import Base
from agentclaw.community.utils.avernet_tenant_guard import register_avernet_tenant_guard

_PRIMARY_KEY = BigInteger().with_variant(Integer, "sqlite")


class _AuditedRow:
    id = Column(_PRIMARY_KEY, primary_key=True, autoincrement=True)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class _TenantRow(_AuditedRow):
    avernet_tenant = Column(String(64), nullable=False, server_default="teamclaw")


class BotCliInstallation(_TenantRow, Base):
    __tablename__ = "ac_bot_cli_installation"
    __table_args__ = (
        UniqueConstraint("avernet_tenant", "env", "owner_id", "bot_id", "cli_code",
                         name="uk_bot_cli_installation"),
    )

    env = Column(String(50), nullable=False)
    owner_id = Column(String(128), nullable=False)
    bot_id = Column(String(100), nullable=False)
    cli_code = Column(String(256), nullable=False)


class SkillSetCli(_TenantRow, Base):
    __tablename__ = "ac_skill_set_cli"
    __table_args__ = (
        UniqueConstraint("avernet_tenant", "env", "skill_set_id", "cli_code", name="uk_skill_set_cli"),
    )

    env = Column(String(50), nullable=False)
    skill_set_id = Column(BigInteger, nullable=False)
    cli_code = Column(String(256), nullable=False)
    user_id = Column(String(128), nullable=False)
    name = Column(String(256))
    command = Column(String(256))
    description = Column(Text)
    icon = Column(Text)


class DefaultSkillSetCliExclusion(_TenantRow, Base):
    __tablename__ = "ac_default_skillset_cli_exclusion"
    __table_args__ = (
        UniqueConstraint("avernet_tenant", "user_id", "bot_id", "skill_set_id", "cli_code",
                         name="uk_default_skillset_cli_exclusion"),
    )

    user_id = Column(String(128), nullable=False)
    bot_id = Column(String(100), nullable=False)
    skill_set_id = Column(BigInteger, nullable=False)
    cli_code = Column(String(256), nullable=False)
    excluded_at = Column(DateTime, nullable=False, server_default=func.now())


for _model in (BotCliInstallation, SkillSetCli, DefaultSkillSetCliExclusion):
    register_avernet_tenant_guard(_model)
