"""AgentRepository.kill_unfinished — closing agents a finished run left behind.

A run reaching FINISH does not mean every spawned agent produced a result: the
orchestrator finishes once it has an answer worth reporting, and a sibling can
still be waiting for capacity at that instant. Observed on the simulator: a
run read COMPLETED while one of its three agents read QUEUED with zero
attempts, which is what a detail page renders as a round stuck "queued".

These tests run on a real SQLite engine with the same dispatch/claim_epoch
shape the runtime uses, so the D28 fence is exercised rather than simulated.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository import registry as om
from agentclaw.community.core.agentswarm.repository.agent import AgentRepository
from agentclaw.community.core.agentswarm.repository.run_dispatch import (
    RunDispatchRepository,
)

TENANT = dm.TenantId("tenant-a")
WORKER = "kill-worker-1"


class _TestDB:
    def __init__(self, engine):
        self._factory = sessionmaker(bind=engine)

    @contextmanager
    def orm_session(self):
        db = self._factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = _TestDB(engine)
    yield db, AgentRepository(db), RunDispatchRepository(db)
    engine.dispose()


def _run_id() -> dm.RunId:
    return dm.RunId(uuid.uuid4().hex)


def _agent(run_id: dm.RunId, status: str, name: str) -> dm.Agent:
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
            name=name,
            objective="o",
            output_schema={},
            boundaries="b",
            parent_goal="g",
        ),
        spawn_round=0,
        status=dm.AgentStatus(status),
        attempts=0,
        idempotency_key=dm.IdempotencyKey(uuid.uuid4().hex),
        output={},
    )


def _rows(db) -> dict[str, object]:
    """Agent rows by name, read straight from the table."""
    session = db._factory()
    try:
        return {
            r.name: r
            for r in session.query(om.AcAgentSwarmAgentModel).all()
        }
    finally:
        session.close()


def _claim(repo: RunDispatchRepository, run_id: dm.RunId) -> int:
    """Claim the run's dispatch and return the epoch the worker now owns."""
    repo.enqueue(run_id, TENANT, deadline_seconds=600)
    claimed = repo.claim_batch(WORKER, [TENANT], 1, 60)
    assert claimed, "dispatch should be claimable"
    return claimed[0]["claim_epoch"]


class TestKillUnfinished:
    def test_queued_and_running_are_closed_completed_is_untouched(self, env):
        db, agents, dispatches = env
        run_id = _run_id()
        epoch = _claim(dispatches, run_id)

        done = _agent(run_id, "COMPLETED", "done")
        queued = _agent(run_id, "QUEUED", "queued")
        running = _agent(run_id, "RUNNING", "running")
        for a in (done, queued, running):
            agents.create(a)

        killed = agents.kill_unfinished(run_id, TENANT, epoch)

        assert killed == 2

        rows = _rows(db)
        assert rows["queued"].status == dm.AgentStatus.KILLED.value
        assert rows["running"].status == dm.AgentStatus.KILLED.value
        # A closed agent records when it was closed, like any terminal status.
        assert rows["queued"].ended_at is not None
        assert rows["running"].ended_at is not None
        # Completed work is not rewritten: it finished under its own terms.
        assert rows["done"].status == dm.AgentStatus.COMPLETED.value
        assert rows["done"].ended_at is None

    def test_second_call_is_a_no_op(self, env):
        """Idempotent: a run swept once has nothing left to sweep."""
        _db, agents, dispatches = env
        run_id = _run_id()
        epoch = _claim(dispatches, run_id)
        agents.create(_agent(run_id, "QUEUED", "q"))

        assert agents.kill_unfinished(run_id, TENANT, epoch) == 1
        assert agents.kill_unfinished(run_id, TENANT, epoch) == 0

    def test_stale_epoch_writes_nothing(self, env):
        """D28: a pod that lost its claim must not close the new owner's rows."""
        _db, agents, dispatches = env
        run_id = _run_id()
        epoch = _claim(dispatches, run_id)
        agents.create(_agent(run_id, "RUNNING", "busy"))

        assert agents.kill_unfinished(run_id, TENANT, epoch - 1) == 0
        assert _rows(_db)["busy"].status == dm.AgentStatus.RUNNING.value

    def test_other_runs_are_untouched(self, env):
        _db, agents, dispatches = env
        mine = _run_id()
        other = _run_id()
        my_epoch = _claim(dispatches, mine)
        _claim(dispatches, other)

        agents.create(_agent(mine, "QUEUED", "mine"))
        agents.create(_agent(other, "QUEUED", "other"))

        assert agents.kill_unfinished(mine, TENANT, my_epoch) == 1
        remaining = [r for r in _rows(_db).values() if r.run_id == str(other)]
        assert len(remaining) == 1
        assert remaining[0].status == dm.AgentStatus.QUEUED.value
