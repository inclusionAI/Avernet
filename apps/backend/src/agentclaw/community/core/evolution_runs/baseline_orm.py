"""ORM model for ``ac_evolution_baseline`` (frozen Benchmark baselines)."""

from sqlalchemy import JSON, Column, DateTime, Index, Integer, String, func

from agentclaw.community.core.base import Base


class EvolutionBaselineModel(Base):
    """Stores active, provisional, stale and retired Benchmark baselines per scope."""

    __tablename__ = "ac_evolution_baseline"
    __table_args__ = (
        Index("idx_evolution_baseline_scope_status", "scope", "status", "gmt_create"),
    )

    baseline_id = Column(String(64), primary_key=True)
    scope = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False)
    source_run_id = Column(String(32), nullable=False)
    conditions_sha256 = Column(String(64), nullable=False)
    target_revision = Column(String(128), nullable=True)
    target_meta = Column(JSON, nullable=True)
    bundle_sha256 = Column(String(71), nullable=True)
    knowledge_overlay_sha256 = Column(String(71), nullable=True)
    scheduled = Column(Integer, nullable=False)
    scored = Column(Integer, nullable=False)
    resolved = Column(Integer, nullable=False)
    unknown = Column(Integer, nullable=False)
    baseline_artifact_uri = Column(String(512), nullable=False)
    provisional_reason = Column(String(512), nullable=True)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
