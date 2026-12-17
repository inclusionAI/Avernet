"""Every terminal path stops the pool before it sweeps.

``_finalize_cancelled`` has always opened with ``set_slice_lost(True)`` and said
why: "in-flight attempts must stop persisting and retried provisioning must not
mint new personas once the cancellation is being applied". The other terminal
paths skipped that step, and the attempt loop -- which only checks the lost flag
between attempts -- happily began the next attempt after the run had ended.

Live evidence (PRE run ``2c5fbb0d``): a retried agent was KILLED at FINISH, its
attempt 1 journaled FAILED 3 s later, and attempt 2 minted a fresh persona 10 s
after the run was terminal. The sweep had already run, so nothing was bound to
that agent; the persona sat ACTIVE until the reaper's next terminal pass.

These tests pin the ordering the race depends on rather than racing the whole
slice machinery: at the instant the terminal sweep runs, the lost flag must
already be set, and the pool must already know.
"""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository import registry as om

from tests.community.core.agentswarm.runtime.handler.test_swarm_slice import (
    TENANT, WORKER, FakeFactory, _TestDB, _build_env,
    _enqueue_and_claim, _finish_decision, _mk_run, _spawn_decision,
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


def _spy_lost_at_sweep(env) -> list[bool]:
    """Record the lost flag as the terminal sweep is entered."""
    seen: list[bool] = []
    original = env.handler._close_unfinished_agents

    async def spy(run_id, tenant, claim_epoch, term):
        seen.append(env.handler._slice_lost.is_set())
        return await original(run_id, tenant, claim_epoch, term)

    env.handler._close_unfinished_agents = spy
    return seen


class TestTerminalPathsStopThePool:

    def test_finish_stops_the_pool_before_sweeping(self, db):
        script = [
            _spawn_decision("a1", "goal-a1"),
            _finish_decision("the answer"),
        ]
        env = _build_env(db, script, FakeFactory(scripts={"a1": [{"n": 1}]}))
        run = _mk_run("finish stops pool")
        claim = _enqueue_and_claim(env, run)
        seen = _spy_lost_at_sweep(env)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        assert seen == [True], "FINISH must set the lost flag before the sweep"
        # The flag reaches the attempt loop, which is the thing that would
        # otherwise mint the next persona.
        assert env.runtime._slice_lost.is_set()

    def test_failure_stops_the_pool_before_sweeping(self, db):
        env = _fatal_env(db)
        run = _mk_run("failure stops pool")
        claim = _enqueue_and_claim(env, run)
        seen = _spy_lost_at_sweep(env)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "fail"
        assert seen == [True], "FAILURE must set the lost flag before the sweep"
        assert env.runtime._slice_lost.is_set()

    def test_stuck_stops_the_pool_before_sweeping(self, db):
        env = _build_env(db, [], FakeFactory())
        run = _mk_run("stuck stops pool")
        claim = _enqueue_and_claim(env, run)
        env.handler._worker_id = WORKER
        seen = _spy_lost_at_sweep(env)

        ref = {"agent_id": "sl1", "name": "sl1",
               "attempts": 1, "error": "slice_lost"}

        async def main():
            # The stuck path is reached from inside a slice, which is what
            # gives the handler an inflight run to fence the flag against.
            env.handler._active_run_id = run.run_id
            try:
                return await env.handler._finalize_stuck_dispatch(
                    run.run_id, TENANT, claim["claim_epoch"], ref,
                )
            finally:
                env.handler._active_run_id = None

        outcome = asyncio.run(main())

        assert outcome == "stuck"
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.STUCK
        assert seen == [True], "STUCK must set the lost flag before the sweep"
        assert env.runtime._slice_lost.is_set()

    def test_cancel_stops_the_pool_before_sweeping(self, db):
        """The reference implementation of this ordering, pinned."""
        env = _build_env(db, [], FakeFactory())
        run = _mk_run("cancel stops pool")
        claim = _enqueue_and_claim(env, run)
        seen = _spy_lost_at_sweep(env)

        async def main():
            # The lost flag is fenced on the inflight run (D28/H4): a lost
            # claim for some other run must not abort this slice.
            env.handler._active_run_id = run.run_id
            try:
                return await env.handler._finalize_cancelled(
                    run.run_id, TENANT, claim["claim_epoch"],
                )
            finally:
                env.handler._active_run_id = None

        outcome = asyncio.run(main())

        assert outcome == "complete"
        assert seen == [True], "CANCEL must set the lost flag before the sweep"
        assert env.runtime._slice_lost.is_set()
