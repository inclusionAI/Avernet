"""Immutable releases. Hash keys preserve exact identity across DB collations."""

from sqlalchemy import JSON, Column, DateTime, Index, String, func

from agentclaw.community.core.base import Base


class EvolutionReleaseModel(Base):
    __tablename__ = "ac_evolution_release"
    __table_args__ = (Index("idx_evolution_release_scope_key", "scope_key"),)

    release_key = Column(String(64), primary_key=True)
    scope_key = Column(String(64), nullable=False)
    env = Column(String(16), nullable=False)
    avernet_tenant = Column(String(64), nullable=False, server_default="teamclaw")
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    payload = Column(JSON, nullable=False)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
