"""Immutable releases. Hash keys preserve exact identity across DB collations."""

from sqlalchemy import JSON, Column, DateTime, String, func

from agentclaw.community.core.base import Base


class EvolutionReleaseModel(Base):
    __tablename__ = "ac_evolution_release"

    release_key = Column(String(64), primary_key=True)
    scope_key = Column(String(64), nullable=False, index=True)
    env = Column(String(16), nullable=False)
    avernet_tenant = Column(String(64), nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    payload = Column(JSON, nullable=False)
