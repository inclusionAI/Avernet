"""ORM model for ``ac_evolution_task_index`` (cross-run incremental analysis index)."""

from sqlalchemy import Column, DateTime, Index, String, UniqueConstraint, func

from agentclaw.community.core.base import Base


class EvolutionTaskIndexModel(Base):
    """Persists per-task evidence fingerprints and latest Judge artifact refs across runs."""

    __tablename__ = "ac_evolution_task_index"
    __table_args__ = (
        UniqueConstraint("scope", "task_key", name="uk_evolution_task_scope_key"),
        Index("idx_evolution_task_scope_status", "scope", "attempt_status"),
    )

    id = Column(String(32), primary_key=True)
    scope = Column(String(64), nullable=False)
    task_key = Column(String(256), nullable=False)
    app = Column(String(64), nullable=False)
    source_namespace = Column(String(64), nullable=False)
    external_id = Column(String(64), nullable=False)
    last_completed_fingerprint = Column(String(64), nullable=True)
    last_run_id = Column(String(32), nullable=True)
    judge_artifact_uri = Column(String(512), nullable=True)
    attempt_status = Column(String(32), nullable=False)
    attempt_fingerprint = Column(String(64), nullable=True)
    attempt_reason = Column(String(512), nullable=True)
    retry_when = Column(String(256), nullable=True)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
