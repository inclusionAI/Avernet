"""RunAgentRefRepository — ac_agent_swarm_run_agent_ref persistence.

Provenance relates to a run's *catalog entry* (``catalog_name``), one row per
entry, written at submit time. It records which stored definition version an
entry resolved to; the run's own catalog snapshot is untouched.
"""
from __future__ import annotations

from sqlalchemy import delete, select

from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository.run_agent_ref import (
    bot_model as bm,
    model as om,
)
from agentclaw.community.core.agentswarm.repository.run_agent_ref.protocol import (
    RunAgentRefRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.agentswarm.utils.tx_retry import retry_repository


@retry_repository
class RunAgentRefRepository(RunAgentRefRepositoryProtocol):

    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def replace_for_run(self, run_id: dm.RunId, tenant: dm.TenantId,
                        refs: list[dm.RunAgentRef]) -> None:
        """Write one run's provenance, idempotently.

        Deletes this run's existing rows first so a replay converges instead of
        colliding on ``uk_run_catalog``.
        """
        with self._db.orm_session() as session:
            session.execute(
                delete(om.AcAgentSwarmRunAgentRefModel).where(
                    om.AcAgentSwarmRunAgentRefModel.run_id == run_id,
                    om.AcAgentSwarmRunAgentRefModel.tenant == tenant,
                    om.AcAgentSwarmRunAgentRefModel.env == get_current_env(),
                )
            )
            for ref in refs:
                session.add(
                    om.AcAgentSwarmRunAgentRefModel(
                        run_id=ref.run_id,
                        tenant=ref.tenant,
                        env=get_current_env(),
                        catalog_name=ref.catalog_name,
                        definition_id=ref.definition_id,
                        definition_row_id=ref.definition_row_id,
                    )
                )

    def get_for_run(self, run_id: dm.RunId,
                    tenant: dm.TenantId) -> dict[str, dm.RunAgentRef]:
        with self._db.orm_session() as session:
            rows = session.execute(
                select(om.AcAgentSwarmRunAgentRefModel).where(
                    om.AcAgentSwarmRunAgentRefModel.run_id == run_id,
                    om.AcAgentSwarmRunAgentRefModel.tenant == tenant,
                    om.AcAgentSwarmRunAgentRefModel.env == get_current_env(),
                    om.AcAgentSwarmRunAgentRefModel.is_deleted == 0,
                )
            ).scalars().all()
            return {
                r.catalog_name: dm.RunAgentRef(
                    run_id=dm.RunId(r.run_id),
                    tenant=dm.TenantId(r.tenant),
                    catalog_name=r.catalog_name,
                    definition_id=dm.AgentDefinitionId(r.definition_id),
                    definition_row_id=int(r.definition_row_id),
                )
                for r in rows
            }

    def replace_bots_for_run(self, run_id: dm.RunId, tenant: dm.TenantId,
                             refs: list[dm.RunAgentBotRef]) -> None:
        """Write one run's bot-reference provenance, idempotently.

        Same convergence rule as :meth:`replace_for_run`: existing rows for the
        run are deleted first so a replay cannot collide on the unique key.
        """
        with self._db.orm_session() as session:
            session.execute(
                delete(bm.AcAgentSwarmRunAgentBotRefModel).where(
                    bm.AcAgentSwarmRunAgentBotRefModel.run_id == run_id,
                    bm.AcAgentSwarmRunAgentBotRefModel.tenant == tenant,
                    bm.AcAgentSwarmRunAgentBotRefModel.env == get_current_env(),
                )
            )
            for ref in refs:
                session.add(
                    bm.AcAgentSwarmRunAgentBotRefModel(
                        # The row key is the run this call is for, not whatever
                        # the reference carries: the adapter cannot know the run
                        # id (it is minted in the service), so a ref may arrive
                        # with the empty placeholder — writing that verbatim
                        # put every run's rows on uk_run_catalog_bot's empty
                        # run_id and the second one collided with 1062.
                        run_id=run_id,
                        tenant=ref.tenant,
                        env=get_current_env(),
                        catalog_name=ref.catalog_name,
                        source_bot_id=ref.source_bot_id,
                        source_owner_id=ref.source_owner_id,
                    )
                )

    def get_bots_for_run(self, run_id: dm.RunId,
                         tenant: dm.TenantId) -> dict[str, dm.RunAgentBotRef]:
        with self._db.orm_session() as session:
            rows = session.execute(
                select(bm.AcAgentSwarmRunAgentBotRefModel).where(
                    bm.AcAgentSwarmRunAgentBotRefModel.run_id == run_id,
                    bm.AcAgentSwarmRunAgentBotRefModel.tenant == tenant,
                    bm.AcAgentSwarmRunAgentBotRefModel.env == get_current_env(),
                    bm.AcAgentSwarmRunAgentBotRefModel.is_deleted == 0,
                )
            ).scalars().all()
            return {
                r.catalog_name: dm.RunAgentBotRef(
                    run_id=dm.RunId(r.run_id),
                    tenant=dm.TenantId(r.tenant),
                    catalog_name=r.catalog_name,
                    source_bot_id=r.source_bot_id,
                    source_owner_id=r.source_owner_id,
                )
                for r in rows
            }
