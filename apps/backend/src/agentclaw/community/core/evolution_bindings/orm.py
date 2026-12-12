from sqlalchemy import JSON, Column, String

from agentclaw.community.core.base import Base


class EvolutionBindingModel(Base):
    __tablename__ = "ac_evolution_binding"

    # Hash of exact (env, tenant, entity_id, bot_id), not of the mutable owner.
    scope_key = Column(String(64), primary_key=True)
    etag = Column(String(32), nullable=False)
    updated_by = Column(String(256), nullable=False)
    payload = Column(JSON, nullable=False)
