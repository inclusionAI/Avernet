from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    Index,
    String,
    UniqueConstraint,
    func,
)

from agentclaw.community.core.base import Base


class EvolutionRunModel(Base):
    """One row owns the run and its single current job; never two queues."""

    __tablename__ = "ac_evolution_run"
    __table_args__ = (
        UniqueConstraint("submission", name="uk_evolution_run_submission"),
        Index("idx_evolution_run_ready", "scope", "state", "created"),
    )
    id = Column(String(32), primary_key=True)
    scope = Column(String(64), nullable=False)
    submission = Column(String(64), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    created = Column(BigInteger, nullable=False)
    deadline = Column(BigInteger, nullable=False)
    state = Column(String(20), nullable=False)
    fence = Column(String(32), nullable=False)
    payload = Column(JSON, nullable=False)
    gmt_create = Column(DateTime, nullable=False, server_default=func.now())
    gmt_modified = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
