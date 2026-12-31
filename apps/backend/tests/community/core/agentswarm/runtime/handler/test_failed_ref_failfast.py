"""Failed-blocking-ref fail-fast tests.

A FAILED agent blocking an ACTIVE (unsatisfied) wait ref aborts the run
through the fenced failure path — both in-slice (post-drain) and at the
rehydrate prologue for a crashed slice — with the dead agent's id,
attempts, and error in the run's error string. Boundaries: a wait-mode
ANY satisfied in the same batch as a failure still succeeds (success
beats failure), a FAILED agent on a ref nobody waits on never aborts
the run, and at most one fail-fast finalize lands per slice.

Drives SwarmRunHandler over the same real-DB harness as
test_swarm_slice.py, with a failing-fake factory for the dead agents.
"""
from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository import registry as om

from tests.community.core.agentswarm.runtime.handler.test_swarm_slice import (
    TENANT, WORKER, _TestDB, FakeFactory, RepeatingLLMProvider, _build_env,
    _config, _enqueue_and_claim, _mk_run, _spawn_decision, _wait_decision,
    _finish_decision, _dispatch_row,
)
from agentclaw.community.plugins.local.agentswarm.llm_stub import (
    StubLLMProvider,
)
from tests.community.core.agentswarm.test_coverage_gaps import _mk_agent


@pytest.fixture()
def db():
    # StaticPool: the slice path offloads repo calls to to_thread workers.
    engine = create_engine(
        "sqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine, tables=[m.__table__ for m in om.ALL_MODELS])
    yield _TestDB(engine)
    engine.dispose()


def _wait_any_decision(*refs) -> str:
    return json.dumps({"kind": "wait", "refs": list(refs), "mode": "any"})


class _DeadSubagent:
    """A subagent that dies at work: its attempts cannot produce a result.

    ``terminal`` mirrors the real non-retryable marker (an exhausted answer
    eval): the pool fails the agent on its first attempt instead of burning
    the retry budget. Not terminal by default, because the fail-fast tests
    pin ``attempts=3``.
    """

    def __init__(self, name: str, terminal: bool = False) -> None:
        self.name = name
        self.executor_id = ""
        self.executor_name = name
        self.terminal = terminal

    async def setup(self) -> None:
        pass

    async def run_task(self, envelope):
        error = RuntimeError("boom forever")
        if self.terminal:
            # The pool's duck-typed "a new attempt would fail the same way".
            error.terminal = True
        raise error

    async def teardown(self) -> None:
        pass

    async def halt(self) -> None:
        pass


class _AlwaysFailsFactory(FakeFactory):
    """FakeFactory whose run_task always raises (a per-script dead agent)."""

    def __init__(self, fail_names: set[str]) -> None:
        super().__init__()
        self.fail_names = fail_names

    def create(self, spec, run, agent_id=None, attempt=1):
        if spec.name in self.fail_names:
            seen = self.creates.get(spec.name, 0)
            self.creates[spec.name] = seen + 1
            return _DeadSubagent(spec.name)
        return super().create(spec, run, agent_id=agent_id, attempt=attempt)


class _FailsOnceFactory(FakeFactory):
    """The first attempt for a name dies; later attempts behave normally.

    The retry path needs both halves: a dead row (which retires its
    objective) and a replacement that actually delivers a result.
    """

    def __init__(self, fail_once: set[str]) -> None:
        super().__init__()
        self.fail_once = fail_once
        self.attempts: dict[str, int] = {}

    def create(self, spec, run, agent_id=None, attempt=1):
        count = self.attempts.get(spec.name, 0) + 1
        self.attempts[spec.name] = count
        if spec.name in self.fail_once and count == 1:
            return _DeadSubagent(spec.name, terminal=True)
        return super().create(spec, run, agent_id=agent_id, attempt=attempt)


class TestFailFastOnFailedBlockingRef:
    """(b) an exhausted FAILED agent blocking the waited ref aborts the run."""

    def test_failed_waited_agent_aborts_run_fenced_failure_path(self, db):
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _finish_decision("never reached"),
        ]
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory)
        run = _with_policy(_mk_run(goal="failfast"), "fail_run")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "fail"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.ERROR
        assert stored.error is not None
        (agent,) = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert agent.status is dm.AgentStatus.FAILED
        assert agent.attempts == 3
        assert agent.agent_id in stored.error
        assert "attempts=3" in stored.error
        assert "boom forever" in stored.error

    def test_unwaited_failed_agent_does_not_abort_run(self, db):
        """(g) a FAILED agent nobody waits on never kills the run."""
        script = [
            _spawn_decision("a1", "objective-a1"),
            _spawn_decision("a2", "objective-a2"),
            _wait_decision("a2"),
            _finish_decision("succeeded despite the dead branch"),
        ]
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory)
        run = _mk_run(goal="unwaited dead branch")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        # StubLLMProvider consumes decisions one per LLM call; the spawn
        # pair decision spawns both in one cohort, then the run follows
        # the scripted wait(a2)/finish and converges on a2's result.
        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        # Rows carry spawn-local composite names ("a1_<12hex>").
        agents = {a.name.split("_", 1)[0]: a
                  for a in env.agent_repo.list_by_run(run.run_id, TENANT)}
        assert agents["a1"].status is dm.AgentStatus.FAILED
        assert agents["a2"].status is dm.AgentStatus.COMPLETED

    def test_success_beats_failure_within_one_batch_any_mode(self, db):
        """(c) one batch lands a success and a failure; ANY still wins."""
        script = [
            _spawn_decision("a1", "objective-a1"),
            _spawn_decision("a2", "objective-a2"),
            _wait_any_decision("a1", "a2"),
            _finish_decision("any beat the dead branch"),
        ]
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory)
        run = _mk_run(goal="success beats failure")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "any beat the dead branch"


class TestRehydrateFailFast:
    """(d) a crashed slice parked mid-wait on a now-FAILED agent aborts."""

    def test_prologue_aborts_before_running_an_orchestrator_turn(self, db):
        env = _build_env(db, [], FakeFactory(),
                         llm=RepeatingLLMProvider(_finish_decision("late")))
        run = _with_policy(_mk_run(goal="rehydrate failfast"), "fail_run")
        claim = _enqueue_and_claim(env, run)

        agent = _mk_agent(run, "a1")
        env.agent_repo.create(agent)
        env.agent_repo.update_status(
            run.run_id, agent.agent_id, TENANT, dm.AgentStatus.FAILED.value,
            attempts=3, error="boom forever", claim_epoch=claim["claim_epoch"],
        )
        env.message_repo.create(dm.Message(
            id=dm.MessageId("m-wait-1"), run_id=run.run_id, tenant=TENANT,
            agent_id=dm.AgentId(run.run_id),
            seq=int(time.time() * 1000) + 1,
            role=dm.MessageRole.DECISION,
            content={"kind": "wait", "refs": ["a1"], "mode": "all"},
        ))

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        # The prologue fires before any orchestrator LLM call: the replay
        # provider's counter must still be zero.
        assert outcome == "fail"
        assert env.llm.calls == 0
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.ERROR
        assert agent.agent_id in stored.error
        assert "boom forever" in stored.error

    def test_satisfied_wait_refs_never_abort_on_resume(self, db):
        # The same crash shape, but the waited ref delivered its result
        # before the crash: the predicate stays quiet and the resumed
        # slice proceeds to the orchestrator's next decision.
        env = _build_env(db, [], FakeFactory(),
                         llm=RepeatingLLMProvider(_finish_decision("resumed")))
        run = _mk_run(goal="rehydrate healthy")
        claim = _enqueue_and_claim(env, run)
        agent = _mk_agent(run, "a1")
        agent.name = "a1"
        env.agent_repo.create(agent)
        env.result_repo.create(dm.AgentResult(
            id=dm.ResultId("result-1"), run_id=run.run_id, tenant=TENANT,
            source_agent_id=agent.agent_id, payload={"done": True},
            artifact_key=None, routed_at=dm.EpochMillis(int(time.time() * 1000)),
        ))
        env.message_repo.create(dm.Message(
            id=dm.MessageId("m-wait-2"), run_id=run.run_id, tenant=TENANT,
            agent_id=dm.AgentId(run.run_id),
            seq=int(time.time() * 1000) + 2,
            role=dm.MessageRole.DECISION,
            content={"kind": "wait", "refs": ["a1"], "mode": "all"},
        ))

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "resumed"


class TestSingleAbortPath:
    """(f) at most one fail-fast finalize per slice (first-fail-wins)."""

    def test_second_abort_is_ignored_single_fenced_write(self, db):
        env = _build_env(db, [], FakeFactory())
        run = _mk_run(goal="guarded abort")
        claim = _enqueue_and_claim(env, run)

        env.handler._finalized = False
        failed_status_writes: list[str] = []
        original_update = env.run_repo.update_status

        def counting_update(run_id, tenant, status, **kwargs):
            if status is dm.RunStatus.FAILED:
                failed_status_writes.append(str(status))
            return original_update(run_id, tenant, status, **kwargs)

        env.run_repo.update_status = counting_update

        failed = {"agent_id": "agent-dead", "name": "a1",
                  "attempts": 3, "error": "boom forever"}
        first = asyncio.run(env.handler._abort_failed_blocking_ref(
            run.run_id, TENANT, failed, claim["claim_epoch"],
        ))
        second = asyncio.run(env.handler._abort_failed_blocking_ref(
            run.run_id, TENANT, failed, claim["claim_epoch"],
        ))

        assert first == second == "fail"
        assert failed_status_writes == ["FAILED"]
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert "agent-dead" in stored.error


class TestDeferredUnspawnedRef:
    """An all-unspawned unsatisfied ref set is a deferral, not a failure."""

    def test_all_unspawned_refs_yield_none_not_slice_lost(self, db):
        env = _build_env(db, [], FakeFactory())
        run = _mk_run(goal="unspawned deferral")
        _enqueue_and_claim(env, run)
        env.handler._worker_id = WORKER

        async def main():
            return await env.handler._await_refs(
                run.run_id, TENANT, ("w4_a", "w6_spawn"), dm.WaitMode.ALL,
                time.monotonic() + 5.0, None,
            )

        outcome = asyncio.run(main())

        # No agent row for either ref: the slice yields cleanly (None) so
        # the orchestrator re-emits the spawn next turn. It must NOT return
        # the slice_lost sentinel nor fail the run.
        assert outcome is None


def _seed_slice_lost_agent(env, run, claim, name="sl1", error="slice_lost"):
    agent = _mk_agent(run, name)
    env.agent_repo.create(agent)
    env.agent_repo.update_status(
        run.run_id, agent.agent_id, TENANT, dm.AgentStatus.FAILED.value,
        attempts=1, error=error, claim_epoch=claim["claim_epoch"],
    )
    return agent


async def _bump(env, run, claim) -> int | None:
    from agentclaw.community.core.agentswarm.runtime.offload import run_blocking
    return await run_blocking(
        env.dispatch_repo.bump_reclaim, run.run_id, TENANT, WORKER,
        claim["claim_epoch"],
    )


class TestSliceLostResultlessReschedule:
    """A resultless FAILED slice_lost agent on an in-slice wait ref must
    trigger an immediate reschedule, not block to the slice deadline."""

    def test_reschedules_immediately_and_counts_one_reclaim(self, db, monkeypatch):
        env = _build_env(db, [], FakeFactory())
        run = _mk_run(goal="slice_lost reschedule")
        claim = _enqueue_and_claim(env, run)
        agent = _seed_slice_lost_agent(env, run, claim)
        env.handler._worker_id = WORKER
        # Assert the immediate-reschedule branch directly. Real DB offloads
        # can take >5s on a loaded xdist runner even without any runtime wait.
        # Entering the completion-wait branch must fail, not just finish within
        # an increased wall-clock allowance.
        wait_for_completions = AsyncMock(
            side_effect=AssertionError("slice_lost must reschedule without waiting"),
        )
        monkeypatch.setattr(env.handler._runtime, "wait_for_completions", wait_for_completions)

        async def main():
            sentinel = await env.handler._await_refs(
                run.run_id, TENANT, ("sl1",), dm.WaitMode.ALL,
                time.monotonic() + 5.0, None,
            )
            assert isinstance(sentinel, dict)
            assert sentinel["_reschedule_slice_lost"]["agent_id"] == agent.agent_id
            bumped = await _bump(env, run, claim)
            await env.handler._release_claim(
                run.run_id, TENANT, claim["claim_epoch"], "slice_lost resultless ref",
            )
            return bumped

        bumped = asyncio.run(main())

        wait_for_completions.assert_not_called()
        assert bumped == 1
        dispatch = _dispatch_row(db, run.run_id)
        assert dispatch["status"] == "READY"
        assert dispatch["reclaims"] == 1
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.RUNNING

    def test_repeated_slice_lost_trips_stuck_after_reclaim_max(self, db):
        env = _build_env(db, [], FakeFactory())
        run = _mk_run(goal="slice_lost stuck")
        claim = _enqueue_and_claim(env, run)
        agent = _seed_slice_lost_agent(env, run, claim)
        env.handler._worker_id = WORKER

        reclaim_max = env.cfg.orchestration.reclaim_max
        ref = {"agent_id": agent.agent_id, "name": "sl1",
               "attempts": 1, "error": "slice_lost"}

        async def main():
            reclaims = 0
            for _ in range(reclaim_max):
                reclaims = await _bump(env, run, claim)
                assert reclaims is not None
                if reclaims > reclaim_max:
                    return await env.handler._finalize_stuck_dispatch(
                        run.run_id, TENANT, claim["claim_epoch"], ref,
                    )
            # One more no-progress reschedule pushes past reclaim_max.
            return await env.handler._finalize_stuck_dispatch(
                run.run_id, TENANT, claim["claim_epoch"], ref,
            )

        outcome = asyncio.run(main())

        assert outcome == "stuck"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.STUCK
        assert stored.termination_reason is dm.TerminationReason.STUCK
        assert "slice_lost reclaim circuit breaker" in (stored.error or "")
        assert str(agent.agent_id) in (stored.error or "")
        assert _dispatch_row(db, run.run_id)["status"] == "DONE"

    def test_non_slice_lost_resultless_failed_still_fails(self, db):
        """Regression pin: a genuine FAILED resultless agent still fails."""
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _finish_decision("never reached"),
        ]
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory)
        run = _with_policy(_mk_run(goal="genuine fail pin"), "fail_run")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "fail"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert "boom forever" in (stored.error or "")

class TestAwaitRefsCancelAbort:
    """A cancel requested while _await_refs is blocked must abort the wait
    promptly (the 0.25s chunk probe), not hang to the wait deadline."""

    def test_cancel_requested_during_wait_returns_promptly(self, db):
        env = _build_env(db, [], FakeFactory())
        run = _mk_run(goal="await cancel abort")
        claim = _enqueue_and_claim(env, run)
        killed = _mk_agent(run, "a1")
        env.agent_repo.create(killed)
        assert env.agent_repo.update_status(
            run.run_id, killed.agent_id, TENANT, dm.AgentStatus.KILLED.value,
            claim_epoch=claim["claim_epoch"],
        )
        assert env.dispatch_repo.request_cancel(run.run_id, TENANT)

        async def main():
            started = time.monotonic()
            result = await env.handler._await_refs(
                run.run_id, TENANT, ("a1",), dm.WaitMode.ALL,
                time.monotonic() + 10.0, None,
            )
            return time.monotonic() - started, result

        elapsed, result = asyncio.run(main())

        assert result is None
        assert elapsed < 5.0


class _PromptRecordingLLM(StubLLMProvider):
    """StubLLMProvider that keeps every user prompt it was handed."""

    def __init__(self, script: list[str]) -> None:
        super().__init__(script=script)
        self.prompts: list[str] = []

    async def complete(self, request):
        self.prompts.append(request.user_prompt)
        return await super().complete(request)


def _with_policy(run: dm.Run, policy: str) -> dm.Run:
    """Attach a run-level failure policy the way the submit service does.

    The slice reads the policy off the rehydrated run row, which carries it in
    request_metadata — so a test that only sets the attribute on the in-memory
    object would pass for the wrong reason.
    """
    run.run_options = dm.RunOptions(agent_failure_policy=policy)
    run.run_options.to_metadata(run.request_metadata)
    return run


class TestContinuePolicy:
    """``agent_failure_policy=continue``: a dead agent must not kill the run.

    The same failure that ``fail_run`` (default) turns into a run-level
    FAILED ends these runs COMPLETED, with the failed agent's objective
    reported to the orchestrator so it can re-plan.
    """

    def test_dead_waited_agent_does_not_fail_the_run(self, db):
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _finish_decision("finished with what survived"),
        ]
        llm = _PromptRecordingLLM(script)
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory, llm=llm)
        run = _with_policy(_mk_run(goal="continue past failure"), "continue")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "finished with what survived"
        assert stored.error is None
        (agent,) = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert agent.status is dm.AgentStatus.FAILED

        # The turn after the failure is told what died, and that the dead
        # agent owes nothing: in_flight must be 0, not 1.
        after = [p for p in llm.prompts if "failed_agents=[agent=" in p]
        assert after, "the failure never reached the orchestrator prompt"
        assert "in_flight_agents=0" in after[0]
        assert "objective='objective-a1'" in after[0]
        assert "boom forever" in after[0]

    def test_empty_refs_wait_survives_a_dead_cohort_member(self, db):
        """An empty-ref wait resolves to the live cohort; one of them dying
        mid-wait must yield the turn, not fail the run — otherwise the
        wave-shaped body that needs this decision would always die at its
        first agent failure."""
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision(),
            _finish_decision("finished with what survived"),
        ]
        llm = _PromptRecordingLLM(script)
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory, llm=llm)
        run = _with_policy(_mk_run(goal="continue past a dead cohort"), "continue")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "finished with what survived"
        assert stored.error is None

    def test_failed_objective_can_be_respawned(self, db):
        """The dedup guard must not refuse a retry of work that never landed."""
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            # Same name, same objective: only the retired dedup entry makes
            # this a legal retry instead of a duplicate dispatch.
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _finish_decision("after one retry"),
        ]
        factory = _AlwaysFailsFactory({"a1"})
        env = _build_env(db, script, factory)
        run = _with_policy(_mk_run(goal="retry the dead objective"), "continue")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        # Two rows: the failed attempt and its replacement, both FAILED
        # because this fake never succeeds.
        assert len(agents) == 2
        assert all(a.status is dm.AgentStatus.FAILED for a in agents)
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.COMPLETED

    def test_no_duplicate_dispatch_while_a_replacement_is_live(self, db):
        """A ref covered by a live agent is not unsatisfiable.

        Spawn names are per-attempt composites, so one bare ref can name a
        dead row AND the replacement running behind it. Without this the
        policy would report the ref as dead and hand the orchestrator a turn
        while its replacement was still working.
        """
        env = _build_env(db, [], FakeFactory())
        run = _with_policy(_mk_run(goal="live replacement"), "continue")
        claim = _enqueue_and_claim(env, run)

        dead = _mk_agent(run, "a1")
        dead.name = "a1_dead00000000"
        env.agent_repo.create(dead)
        env.agent_repo.update_status(
            run.run_id, dead.agent_id, TENANT, dm.AgentStatus.FAILED.value,
            attempts=1, error="boom forever", claim_epoch=claim["claim_epoch"],
        )
        live = _mk_agent(run, "a1")
        live.name = "a1_live00000000"
        env.agent_repo.create(live)

        resolved = asyncio.run(env.handler.store.first_failed_wait_ref(
            run.run_id, TENANT, ("a1",),
        ))
        assert resolved is None

        # Once the replacement is gone too, the ref really is unsatisfiable.
        env.agent_repo.update_status(
            run.run_id, live.agent_id, TENANT, dm.AgentStatus.KILLED.value,
            claim_epoch=claim["claim_epoch"],
        )
        resolved = asyncio.run(env.handler.store.first_failed_wait_ref(
            run.run_id, TENANT, ("a1",),
        ))
        assert resolved is not None
        assert resolved["name"] == "a1_dead00000000"


class TestContinuePolicyOnResume:
    """The rehydrate prologue honours the policy for a crashed slice."""

    def test_prologue_takes_a_turn_instead_of_aborting(self, db):
        env = _build_env(db, [], FakeFactory(),
                         llm=RepeatingLLMProvider(_finish_decision("resumed")))
        run = _with_policy(_mk_run(goal="resume with a dead ref"), "continue")
        claim = _enqueue_and_claim(env, run)

        agent = _mk_agent(run, "a1")
        env.agent_repo.create(agent)
        env.agent_repo.update_status(
            run.run_id, agent.agent_id, TENANT, dm.AgentStatus.FAILED.value,
            attempts=3, error="boom forever", claim_epoch=claim["claim_epoch"],
        )
        env.message_repo.create(dm.Message(
            id=dm.MessageId("m-wait-continue"), run_id=run.run_id, tenant=TENANT,
            agent_id=dm.AgentId(run.run_id),
            seq=int(time.time() * 1000) + 1,
            role=dm.MessageRole.DECISION,
            content={"kind": "wait", "refs": ["a1"], "mode": "all"},
        ))

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        # fail_run would have returned here with zero LLM calls.
        assert outcome == "complete"
        assert env.llm.calls > 0
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "resumed"

    def test_each_failure_may_be_retried(self, db):
        """Repeated failures never wedge: every dead attempt retires its own
        dedup entry, so the next re-spawn is a legal retry."""
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _finish_decision("gave up after three dead attempts"),
        ]
        env = _build_env(db, script, _AlwaysFailsFactory({"a1"}))
        run = _with_policy(_mk_run(goal="retry until the budget runs out"),
                           "continue")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert len(agents) == 3
        assert all(a.status is dm.AgentStatus.FAILED for a in agents)
        assert env.run_repo.get(run.run_id, TENANT).final_answer == (
            "gave up after three dead attempts")

    def test_a_delivered_retry_is_a_duplicate_again(self, db):
        """The retry exemption is spent by the retry.

        Retiring the dead objective is what lets the orchestrator re-dispatch
        it; once the replacement delivers a result the objective is finished
        work again, and a third spawn must be refused by the guard rather than
        quietly creating another agent.
        """
        script = [
            _spawn_decision("a1", "objective-a1"),
            _wait_decision("a1"),
            _spawn_decision("a1", "objective-a1"),   # the retry: allowed
            _wait_decision("a1"),
            _spawn_decision("a1", "objective-a1"),   # delivered: rejected
            _finish_decision("done after one retry"),
        ]
        env = _build_env(db, script, _FailsOnceFactory({"a1"}))
        run = _with_policy(_mk_run(goal="one retry, then dedup"), "continue")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert len(agents) == 2
        assert {a.status for a in agents} == {
            dm.AgentStatus.FAILED, dm.AgentStatus.COMPLETED}
        kinds = [g.kind for g in env.guard_repo.list_by_run(run.run_id, TENANT)]
        assert dm.GuardKind.DEDUPE_REJECT in kinds

    def test_a_keyed_retry_survives_rewording_and_delivery_closes_it(self, db):
        """The keyed lifecycle, end to end.

        The retry's objective is reworded, so only the key can hold the work:
        the replacement lands, its delivery puts the key back under dedup, and
        a third spawn of the same key is refused after the worker is gone.
        """
        script = [
            _spawn_decision("a1", "objective-a1", key="k1"),
            _wait_decision("a1"),
            # The retry: same key, reworded objective — only the key matches.
            _spawn_decision("a1", "re-planned: objective a1", key="k1"),
            _wait_decision("a1"),
            # Delivered: the key is held again.
            _spawn_decision("a1", "yet another wording", key="k1"),
            _finish_decision("done after one keyed retry"),
        ]
        env = _build_env(db, script, _FailsOnceFactory({"a1"}),
                         config=_config(spawn_keys_enabled=True))
        run = _with_policy(_mk_run(goal="keyed retry lifecycle"), "continue")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert len(agents) == 2
        assert {a.task_spec.key for a in agents} == {"k1"}
        assert {a.task_spec.objective for a in agents} == {
            "objective-a1", "re-planned: objective a1"}
        assert {a.status for a in agents} == {
            dm.AgentStatus.FAILED, dm.AgentStatus.COMPLETED}
        rejected = [g for g in env.guard_repo.list_by_run(run.run_id, TENANT)
                    if g.kind is dm.GuardKind.DEDUPE_REJECT]
        assert [g.details.get("key") for g in rejected] == ["k1"]
