"""ORM model for ``ac_agent_swarm_run_agent_bot_ref``.

The bot-reference half of run provenance. ``ac_agent_swarm_run_agent_ref``
records which *definition* a catalog entry came from, and both its identity
columns are NOT NULL — a bot reference has neither, and the migration policy
refuses relaxing them (a column's nullability is a shape rewrite, not an
addition). So the third roster form gets its own record rather than a sentinel
value in a column that means "definition".

Like its sibling, a row relates to the **catalog entry**, not to a spawned agent
instance: ``catalog_name`` joins to ``AgentSpec.name`` inside
``ac_agent_swarm_run.agent_catalog``, and one entry may spawn several agents.
Nothing here is added to the catalog snapshot, which is what keeps run snapshots
readable by releases that predate bot references.
"""
from __future__ import annotations

from sqlalchemy import Column, Index

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.repository.base import (
    _AgentSwarmBase,
    _ID128,
)


class AcAgentSwarmRunAgentBotRefModel(_AgentSwarmBase, Base):
    """Which Bot one catalog entry of one run was exported from."""

    __tablename__ = "ac_agent_swarm_run_agent_bot_ref"

    run_id = Column(_ID128, nullable=False)
    catalog_name = Column(_ID128, nullable=False)
    # The Bot this entry's document was exported from, and its owner — a bot_id
    # is not globally unique (the reserved ``default`` bot has a row per
    # account), so the pair addresses the row the same way every bot source
    # elsewhere in the manifest grammar does.
    source_bot_id = Column(_ID128, nullable=False)
    source_owner_id = Column(_ID128, nullable=False)

    __table_args__ = (
        Index(
            "uk_run_catalog_bot",
            "env", "tenant", "run_id", "catalog_name",
            unique=True,
        ),
        Index("idx_prov_run_bot", "env", "tenant", "run_id"),
    )