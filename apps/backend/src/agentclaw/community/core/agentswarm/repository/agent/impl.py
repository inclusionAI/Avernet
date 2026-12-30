"""AgentRepository — ac_agent_swarm_agent persistence (D19 no-await-in-session)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, update

from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository.agent import model as om
from agentclaw.community.core.agentswarm.repository.run_dispatch import model as om_dispatch
from agentclaw.community.core.agentswarm.repository.agent.protocol import (
    AgentRepositoryProtocol,
)
from agentclaw.community.core.agentswarm.repository.decode import (
    _decode_agent_status, _decode_bot_state,
)
from agentclaw.community.core.agentswarm.repository.types import _dumps, _loads, _now_ms
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.agentswarm.utils.tx_retry import retry_repository


@retry_repository
class AgentRepository(AgentRepositoryProtocol):

    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def create(self, agent: dm.Agent) -> dm.Agent:
        with self._db.orm_session() as session:
            row = om.AcAgentSwarmAgentModel(
                agent_id=agent.agent_id,
                run_id=agent.run_id,
                tenant=agent.tenant,
                parent_agent_id=agent.parent_agent_id,
                depth=agent.depth,
                name=agent.name,
                role=agent.role,
                kind=agent.kind.value,
                task_spec=_dumps({
                    "name": agent.task_spec.name,
                    "objective": agent.task_spec.objective,
                    "output_schema": agent.task_spec.output_schema,
                    "boundaries": agent.task_spec.boundaries,
                    "parent_goal": agent.task_spec.parent_goal,
                    "key": agent.task_spec.key,
                }),
                spawn_round=agent.spawn_round,
                status=agent.status.value,
                attempts=agent.attempts,
                idempotency_key=agent.idempotency_key,
                output=_dumps(agent.output),
                error=agent.error,
                bot_id=agent.bot_id,
                bot_state=agent.bot_state.value if agent.bot_state else None,
                started_at=agent.started_at,
                ended_at=agent.ended_at,
            )
            session.add(row)
        return agent

    def get(self, run_id: dm.RunId, agent_id: dm.AgentId, tenant: dm.TenantId) -> dm.Agent | None:
        with self._db.orm_session() as session:
            row = session.execute(
                select(om.AcAgentSwarmAgentModel).where(
                    om.AcAgentSwarmAgentModel.run_id == run_id,
                    om.AcAgentSwarmAgentModel.agent_id == agent_id,
                    om.AcAgentSwarmAgentModel.tenant == tenant,
                    om.AcAgentSwarmAgentModel.is_deleted.is_(False),
                )
            ).scalar_one_or_none()
            return self._to_domain(row, tenant) if row else None

    def list_by_run(self, run_id: dm.RunId, tenant: dm.TenantId) -> list[dm.Agent]:
        with self._db.orm_session() as session:
            rows = session.execute(
                select(om.AcAgentSwarmAgentModel).where(
                    om.AcAgentSwarmAgentModel.run_id == run_id,
                    om.AcAgentSwarmAgentModel.tenant == tenant,
                    om.AcAgentSwarmAgentModel.is_deleted.is_(False),
                ).order_by(om.AcAgentSwarmAgentModel.id)
            ).scalars().all()
            return [self._to_domain(r, tenant) for r in rows]

    def list_by_run_with_rows(self, run_id: dm.RunId,
                              tenant: dm.TenantId) -> list[tuple[int, dm.Agent]]:
        with self._db.orm_session() as session:
            rows = session.execute(
                select(om.AcAgentSwarmAgentModel.id,
                       om.AcAgentSwarmAgentModel).where(
                    om.AcAgentSwarmAgentModel.run_id == run_id,
                    om.AcAgentSwarmAgentModel.tenant == tenant,
                    om.AcAgentSwarmAgentModel.is_deleted.is_(False),
                ).order_by(om.AcAgentSwarmAgentModel.id)
            ).all()
            return [(r[0], self._to_domain(r[1], tenant)) for r in rows]

    def update_status(self, run_id: dm.RunId, agent_id: dm.AgentId, tenant: dm.TenantId,
                      status: str | None, attempts: int | None = None,
                      output: dict | None = None, error: str | None = None,
                      bot_id: str | None = None, bot_state: str | None = None,
                      started_at: int | None = None,
                      claim_epoch: int = 0) -> bool:
        values: dict[str, Any] = {}
        if status is not None:
            # ``None`` means "this write does not speak about status": the
            # bot-state mirror updates a parked persona's columns without
            # regressing a running agent back to QUEUED.
            values["status"] = status
            values["ended_at"] = _now_ms() if status in ("COMPLETED", "FAILED", "KILLED") else None
        if started_at is not None:
            # First start wins. A retry re-enters the same agent row, and the
            # surface should read when the agent first began, not when its
            # last attempt did.
            values["started_at"] = func.coalesce(
                om.AcAgentSwarmAgentModel.started_at, started_at)
        if attempts is not None:
            values["attempts"] = attempts
        if error is not None:
            values["error"] = error
        if output is not None:
            values["output"] = _dumps(output)
        if bot_id is not None:
            values["bot_id"] = bot_id
        if bot_state is not None:
            values["bot_state"] = bot_state
        if not values:
            return False
        # D28 fencing, the run row's own rule: an agent's terminal state is
        # slice-owned, and a stale pod (lease lost, epoch bumped by the
        # reclaimer) must not overwrite the agent row the new owner is
        # executing against. claim_epoch mirrors RunRepository.update_status
        # exactly — the write lands only on the dispatch row's CURRENT epoch.
        dispatch_epoch_current = (
            select(om_dispatch.AcAgentSwarmRunDispatchModel.dispatch_id).where(
                om_dispatch.AcAgentSwarmRunDispatchModel.run_id == run_id,
                om_dispatch.AcAgentSwarmRunDispatchModel.tenant == tenant,
                om_dispatch.AcAgentSwarmRunDispatchModel.claim_epoch == claim_epoch,
                om_dispatch.AcAgentSwarmRunDispatchModel.is_deleted.is_(False),
            ).exists()
        )
        with self._db.orm_session() as session:
            result = session.execute(
                update(om.AcAgentSwarmAgentModel).where(
                    om.AcAgentSwarmAgentModel.run_id == run_id,
                    om.AcAgentSwarmAgentModel.agent_id == agent_id,
                    om.AcAgentSwarmAgentModel.tenant == tenant,
                    om.AcAgentSwarmAgentModel.is_deleted.is_(False),
                    dispatch_epoch_current,
                ).values(**values)
            )
        return result.rowcount > 0

    def kill_unfinished(self, run_id: dm.RunId, tenant: dm.TenantId,
                        claim_epoch: int = 0) -> int:
        """Close out agents still queued or running when the run ends.

        A run reaching FINISH does not guarantee every spawned agent produced
        a result: the orchestrator may finish as soon as it has something to
        report, while a sibling is still waiting for capacity. Leaving those
        rows QUEUED strands them — the run reads COMPLETED and the agent reads
        "queued" forever, which is what a detail page shows and what an
        operator has to explain.

        KILLED is the accurate status: the agent did not fail, and it did not
        complete; the run stopped before it could run. Both QUEUED (never
        started) and RUNNING (mid-flight at the boundary) are swept, because
        neither will ever be resumed once the run is terminal.

        Same D28 fence as update_status: only the dispatch's current epoch may
        close agents, so a stale pod cannot kill rows a new owner is working on.
        Returns how many rows it closed.
        """
        dispatch_epoch_current = (
            select(om_dispatch.AcAgentSwarmRunDispatchModel.dispatch_id).where(
                om_dispatch.AcAgentSwarmRunDispatchModel.run_id == run_id,
                om_dispatch.AcAgentSwarmRunDispatchModel.tenant == tenant,
                om_dispatch.AcAgentSwarmRunDispatchModel.claim_epoch == claim_epoch,
                om_dispatch.AcAgentSwarmRunDispatchModel.is_deleted.is_(False),
            ).exists()
        )
        with self._db.orm_session() as session:
            result = session.execute(
                update(om.AcAgentSwarmAgentModel).where(
                    om.AcAgentSwarmAgentModel.run_id == run_id,
                    om.AcAgentSwarmAgentModel.tenant == tenant,
                    om.AcAgentSwarmAgentModel.is_deleted.is_(False),
                    om.AcAgentSwarmAgentModel.status.in_(
                        (dm.AgentStatus.QUEUED.value, dm.AgentStatus.RUNNING.value)),
                    dispatch_epoch_current,
                ).values(
                    status=dm.AgentStatus.KILLED.value,
                    ended_at=_now_ms(),
                )
            )
            return result.rowcount

    def purge_run(self, run_id: dm.RunId, tenant: dm.TenantId) -> int:
        with self._db.orm_session() as session:
            result = session.execute(
                delete(om.AcAgentSwarmAgentModel).where(
                    om.AcAgentSwarmAgentModel.run_id == run_id,
                    om.AcAgentSwarmAgentModel.tenant == tenant,
                )
            )
        return result.rowcount

    @staticmethod
    def _to_domain(row: om.AcAgentSwarmAgentModel, tenant: dm.TenantId) -> dm.Agent:
        ts_raw = _loads(row.task_spec) or {}
        return dm.Agent(
            agent_id=dm.AgentId(row.agent_id),
            run_id=dm.RunId(row.run_id),
            tenant=row.tenant,
            parent_agent_id=dm.AgentId(row.parent_agent_id) if row.parent_agent_id else None,
            depth=row.depth,
            name=row.name,
            role=row.role or "",
            kind=dm.AgentKind(row.kind),
            task_spec=dm.TaskEnvelope(**ts_raw),
            spawn_round=row.spawn_round,
            status=_decode_agent_status(row.status),
            attempts=row.attempts,
            idempotency_key=dm.IdempotencyKey(row.idempotency_key),
            output=_loads(row.output) or {},
            error=row.error,
            bot_id=dm.BotId(row.bot_id) if row.bot_id else None,
            bot_state=_decode_bot_state(row.bot_state),
            started_at=dm.EpochMillis(row.started_at) if row.started_at else None,
            ended_at=dm.EpochMillis(row.ended_at) if row.ended_at else None,
        )