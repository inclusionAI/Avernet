"""A turn the orchestrator cannot decode is retried before the run ends.

``repair_max`` bounds the re-ask of ONE turn: three consecutive replies the
parser cannot decode and ``decide_turn`` returns ``NO_DECISION``, which the
handler used to finalize immediately. That made a transient provider failure
indistinguishable from a finished run: the siblings' completed results were
discarded and the agents still provisioning were killed with it.

Live evidence (PRE 2026-12-17, ``max_width=4``, 8 runs): two runs
(``632b18c0``, ``30a3da8b``) died ``FAILED / no_decision`` 104-129 s after the
first agent result landed -- exactly three orchestrator calls -- while three
sibling agents were mid-provisioning. Both had already produced usable work.

Two behaviours are pinned here:

* a decodable turn after a failure keeps the run alive (and the failed reply
  is persisted with its raw text, because a NO_DECISION run otherwise leaves
  no trace of what the model actually said);
* the retry budget is bounded, so a provider that is genuinely gone still
  ends the run.
"""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.domain.models import INVALID_DECISION_KIND
from agentclaw.community.core.agentswarm.orchestration.guards import GuardService
from agentclaw.community.core.agentswarm.orchestration.orchestrator import (
    Orchestrator,
)
from agentclaw.community.core.agentswarm.orchestration.decision_parser import (
    DecisionParser,
)
from agentclaw.community.core.agentswarm.orchestration.state import RunState
from agentclaw.community.core.agentswarm.repository import registry as om
from agentclaw.community.plugins.local.agentswarm.llm_stub import StubLLMProvider

from tests.community.core.agentswarm.runtime.handler.test_swarm_slice import (
    TENANT, WORKER, FakeFactory, RepeatingLLMProvider, _TestDB, _build_env,
    _config, _enqueue_and_claim, _finish_decision, _mk_run, _spawn_decision,
    _wait_decision,
)

GARBAGE = "Sure! Here is my plan: first I will look at the results."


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


def _orchestrator_messages(env, run):
    return env.message_repo.list_by_agent(
        run.run_id, dm.AgentId(run.run_id), TENANT,
    )


def _decision_contents(env, run):
    return [m.content for m in _orchestrator_messages(env, run)
            if m.role is dm.MessageRole.DECISION]


def _run_slice(env, run):
    claim = _enqueue_and_claim(env, run)
    return asyncio.run(env.handler.handle_slice(
        run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
    ))


class TestNoDecisionRetry:

    def test_a_decodable_retry_keeps_the_run_alive(self, db):
        script = [
            GARBAGE,
            _spawn_decision("a1", "goal-a1"),
            _wait_decision("a1"),
            _finish_decision("the answer"),
        ]
        env = _build_env(
            db, script, FakeFactory(scripts={"a1": [{"n": 1}]}),
            config=_config(repair_max=0, no_decision_retry_max=1,
                           no_decision_retry_backoff=0.0),
        )
        run = _mk_run("no_decision retry recovers")

        outcome = _run_slice(env, run)

        stored = env.run_repo.get(run.run_id, TENANT)
        assert outcome != "retry"
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.termination_reason is dm.TerminationReason.FINISH
        assert stored.final_answer == "the answer"
        # One wasted call, then the run continued through spawn -> wait ->
        # finish: the failure cost a turn, not the run.
        assert env.llm.call_count == 4

    def test_the_failed_reply_is_persisted_with_its_raw_text(self, db):
        script = [
            GARBAGE,
            _spawn_decision("a1", "goal-a1"),
            _wait_decision("a1"),
            _finish_decision("the answer"),
        ]
        env = _build_env(
            db, script, FakeFactory(scripts={"a1": [{"n": 1}]}),
            config=_config(repair_max=0, no_decision_retry_max=1,
                           no_decision_retry_backoff=0.0),
        )
        run = _mk_run("no_decision records the reply")

        _run_slice(env, run)

        decisions = _decision_contents(env, run)
        assert [d["kind"] for d in decisions] == [
            INVALID_DECISION_KIND, "spawn_agent", "wait", "finish",
        ]
        failed = decisions[0]
        assert failed["raw_text"] == GARBAGE
        assert failed["error"]

    def test_retries_are_bounded_then_no_decision_is_terminal(self, db):
        env = _build_env(
            db, [], FakeFactory(),
            config=_config(repair_max=0, no_decision_retry_max=2,
                           no_decision_retry_backoff=0.0),
            llm=RepeatingLLMProvider(GARBAGE),
        )
        run = _mk_run("no_decision budget")

        _run_slice(env, run)

        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.NO_DECISION
        # repair_max=0 -> one call per turn, retry budget 2 -> three turns.
        assert env.llm.calls == 3
        assert [d["kind"] for d in _decision_contents(env, run)] == [
            INVALID_DECISION_KIND,
        ] * 3

    def test_zero_retry_budget_keeps_the_previous_behaviour(self, db):
        """The pre-change path, pinned: one bad turn ends the run."""
        script = [
            GARBAGE,
            _spawn_decision("a1", "goal-a1"),
            _wait_decision("a1"),
            _finish_decision("the answer"),
        ]
        env = _build_env(
            db, script, FakeFactory(scripts={"a1": [{"n": 1}]}),
            config=_config(repair_max=0, no_decision_retry_max=0),
        )
        run = _mk_run("no_decision budget zero")

        _run_slice(env, run)

        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.NO_DECISION
        # The run row carries the cause, not just the verdict.
        assert stored.error == "decision_unparseable: no JSON object found"
        assert env.llm.call_count == 1


def test_a_parsed_turn_clears_the_consecutive_failure_streak():
    run = _mk_run("no_decision streak")
    state = RunState(run=run)
    state.no_decision_retries = 2
    orchestrator = Orchestrator(
        llm=StubLLMProvider(script=[_finish_decision("ok")]),
        parser=DecisionParser(),
        guards=GuardService(max_width=8, max_depth=5),
        config=_config(repair_max=0),
    )

    asyncio.run(orchestrator.decide_turn(
        run, state, result_getter=lambda rid: [],
    ))

    assert state.no_decision_retries == 0
