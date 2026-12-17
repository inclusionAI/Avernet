"""Every terminal path closes the agents it did not wait for.

A run can reach a terminal state while siblings are still QUEUED: FINISH fires
once the orchestrator has something to report, FAILURE fires on the first agent
that exhausts its attempts, CANCEL lands mid-slice. The first version of this
sweep ran only on FINISH, so a failed run kept its queued agents — seen on the
simulator as a CREATE_FAILED run whose three surviving agents read QUEUED under
a run reading FAILED.

These tests spy on the sweep rather than racing the whole slice machinery: the
fake executors in this suite really run their agents, so an agent planted
before handle_slice can legitimately finish on its own and would prove nothing
about the terminal path. What each terminal path must do — call the sweep, once,
with its own claim epoch — is what these assert.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository import registry as om

from tests.community.core.agentswarm.runtime.handler.test_swarm_slice import (
    TENANT, WORKER, _TestDB, _enqueue_and_claim, _mk_run,
)
from tests.community.core.agentswarm.runtime.handler.test_fatal_slice import (
    _fatal_env,
)


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine, tables=[m.__table__ for m in om.ALL_MODELS])
    yield _TestDB(engine)
    engine.dispose()


def _spy_sweep(env) -> list[tuple]:
    """Record every sweep the handler performs, then delegate to the real one."""
    calls: list[tuple] = []
    original = env.handler._close_unfinished_agents

    async def spy(run_id, tenant, claim_epoch, term):
        calls.append((dm.RunId(str(run_id)), str(tenant), claim_epoch,
                      term.value if term is not None else None))
        return await original(run_id, tenant, claim_epoch, term)

    env.handler._close_unfinished_agents = spy
    return calls


class TestTerminalPathsSweep:
    """The sweep is reached from every terminal outcome, not only success."""

    def test_failure_sweeps(self, db):
        """The simulator case: a fatal slice finalizes FAILED."""
        env = _fatal_env(db)
        run = _mk_run("fatal sweeps")
        claim = _enqueue_and_claim(env, run)
        calls = _spy_sweep(env)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "fail"
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.FAILED
        assert len(calls) == 1, f"failure must sweep exactly once, got {calls}"
        swept_run, swept_tenant, swept_epoch, swept_term = calls[0]
        assert swept_run == run.run_id
        assert swept_tenant == str(TENANT)
        assert swept_epoch == claim["claim_epoch"]
        assert swept_term == dm.TerminationReason.ERROR.value

    def test_force_fail_sweeps(self, db):
        """The worker's unrecoverable-error path is terminal too."""
        env = _fatal_env(db)
        run = _mk_run("force fail sweeps")
        claim = _enqueue_and_claim(env, run)

        swept: list[tuple] = []
        original = env.agent_repo.kill_unfinished

        def spy(run_id, tenant, claim_epoch=0):
            swept.append((str(run_id), str(tenant), claim_epoch))
            return original(run_id, tenant, claim_epoch)

        env.agent_repo.kill_unfinished = spy

        ok = env.handler.force_fail(
            run.run_id, TENANT, claim["claim_epoch"], "boom", WORKER)

        assert ok is True
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.FAILED
        assert swept == [(str(run.run_id), str(TENANT), claim["claim_epoch"])]

    def test_fenced_failure_does_not_sweep(self, db):
        """D28: a stale epoch unwinds as a lost slice and touches nothing."""
        env = _fatal_env(db)
        run = _mk_run("fenced fatal")
        claim = _enqueue_and_claim(env, run)
        stale = claim["claim_epoch"]
        calls = _spy_sweep(env)

        env.dispatch_repo.renew_lease(run.run_id, TENANT, WORKER, -1, stale)
        env.dispatch_repo.reclaim_batch("worker-2", 10, 60)

        # A stale epoch unwinds as a retry for the new owner rather than
        # terminalising the run under the old claim.
        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, stale, worker_id=WORKER,
        ))
        assert outcome == "retry"

        # Fenced off before any sweep: a stale pod must not close agents the
        # new owner is working on.
        assert calls == []


class TestSweepClosesAgents:
    """The sweep itself, against a real table."""

    def test_queued_and_running_are_killed_completed_is_kept(self, db):
        _db, env = db, _fatal_env(db)
        run = _mk_run("sweep shapes")
        claim = _enqueue_and_claim(env, run)

        for name, status in (("queued", dm.AgentStatus.QUEUED),
                             ("running", dm.AgentStatus.RUNNING),
                             ("done", dm.AgentStatus.COMPLETED)):
            env.agent_repo.create(_mk_agent(run.run_id, status, name))

        asyncio.run(env.handler._close_unfinished_agents(
            run.run_id, TENANT, claim["claim_epoch"], dm.TerminationReason.ERROR))

        session = db._factory()
        try:
            got = {r.name: r.status for r in session.query(
                om.AcAgentSwarmAgentModel).all()}
        finally:
            session.close()
        assert got == {
            "queued": dm.AgentStatus.KILLED.value,
            "running": dm.AgentStatus.KILLED.value,
            "done": dm.AgentStatus.COMPLETED.value,
        }

    def test_sweep_failure_does_not_raise(self, db):
        """Cleanup must never derail the terminal write."""
        _db, env = db, _fatal_env(db)
        run = _mk_run("sweep raises")
        claim = _enqueue_and_claim(env, run)

        def boom(*a, **k):
            raise RuntimeError("sweep broke")

        env.agent_repo.kill_unfinished = boom

        # No exception: the run is already going terminal, and a missed sweep
        # is recoverable by the reaper's terminal pass.
        asyncio.run(env.handler._close_unfinished_agents(
            run.run_id, TENANT, claim["claim_epoch"], dm.TerminationReason.ERROR))


def _mk_agent(run_id: dm.RunId, status: dm.AgentStatus, name: str) -> dm.Agent:
    return dm.Agent(
        agent_id=dm.AgentId(uuid.uuid4().hex),
        run_id=run_id,
        tenant=TENANT,
        parent_agent_id=None,
        depth=0,
        name=name,
        role="r",
        kind=dm.AgentKind.LLM,
        task_spec=dm.TaskEnvelope(
            name=name, objective="o", output_schema={},
            boundaries="b", parent_goal="g",
        ),
        spawn_round=0,
        status=status,
        attempts=0,
        idempotency_key=dm.IdempotencyKey(uuid.uuid4().hex),
        output={},
    )
