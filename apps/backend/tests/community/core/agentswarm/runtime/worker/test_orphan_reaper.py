"""Maintenance reaper tests (async-run-and-resume 4.1/4.2): the worker's
third task pages RUNNING runs, probes dispatch claimability consistently with
the claim predicates, re-enqueues queue orphans behind the uk_dispatch_run
convergence point, and forces a fenced terminal TIMED_OUT for orphans
past their wall-clock deadline — emitting one stuck/orphan guard event
per acted run. Real _TestDB (StaticPool: the sweep drives repositories
via runtime.offload.run_blocking), hand-fakes only — no MagicMock.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository import registry as om
from agentclaw.community.core.agentswarm.config.settings import (
    AgentSwarmConfig, AgentSwarmDrainConfig, AgentSwarmMaintenanceConfig,
    AgentSwarmOrchestrationConfig,
)
from agentclaw.community.core.agentswarm.runtime.worker import AgentSwarmWorker
from agentclaw.community.core.agentswarm.runtime.worker import impl as worker_impl
from agentclaw.community.plugin_api.cache import CacheLockInfrastructureError
from agentclaw.community.plugins.local.cache import MemoryCachePlugin
from agentclaw.community.utils.env_utils import get_current_env

from tests.community.core.agentswarm.runtime.handler.test_swarm_slice import (
    TENANT, FakeFactory, RepeatingLLMProvider, _TestDB, _build_env,
    _finish_decision, _mk_run,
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


def _now_ms() -> int:
    return int(time.time() * 1000)


def _reaper_config(**orch_overrides) -> AgentSwarmConfig:
    # lease_seconds=1 shrinks the submit-grace window to 1s; reaper
    # fixtures age runs past it declaratively via started_at.
    orch = AgentSwarmOrchestrationConfig(
        slice_max_seconds=0.2,
        slice_interval=0.0,
        orchestrator_turn_interval=0.01,
        lease_seconds=1,
    )
    if orch_overrides:
        import dataclasses
        orch = dataclasses.replace(orch, **orch_overrides)
    return AgentSwarmConfig(orchestration=orch, message_retention_tail=50)


def _aged_run(age_ms: int, **kwargs) -> dm.Run:
    run = _mk_run(**kwargs)
    run.started_at = dm.EpochMillis(_now_ms() - age_ms)
    if run.active_idempotency_key is None:
        run.active_idempotency_key = dm.IdempotencyKey(uuid.uuid4().hex)
    return run


def _mk_worker(env, config: AgentSwarmConfig | None = None) -> AgentSwarmWorker:
    return AgentSwarmWorker(
        config=config or env.cfg, handler=env.handler, dispatch_repo=env.dispatch_repo,
        run_repo=env.run_repo, guard_repo=env.guard_repo,
        attempt_repo=env.attempt_repo,
    )


def _dispatch_rows(db, run_id) -> list:
    with db.orm_session() as session:
        rows = session.execute(
            select(om.AcAgentSwarmRunDispatchModel).where(
                om.AcAgentSwarmRunDispatchModel.run_id == run_id,
            )
        ).scalars().all()
        return [
            {"status": r.status, "claim_epoch": r.claim_epoch,
             "reclaims": r.reclaims, "progress_marker": r.progress_marker}
            for r in rows
        ]


def _stuck_orphan_events(env, run) -> list[dm.GuardEvent]:
    return [
        e for e in env.guard_repo.list_by_run(run.run_id, run.tenant)
        if e.kind is dm.GuardKind.STUCK
    ]


class _FlakyProbeJobRepo:
    """Hand-fake wrapper: get_run_dispatch always raises for one target run."""

    def __init__(self, inner, failing_run_id) -> None:
        self._inner = inner
        self._failing_run_id = str(failing_run_id)

    def get_run_dispatch(self, run_id, tenant):
        if str(run_id) == self._failing_run_id:
            raise RuntimeError("db down mid-probe")
        return self._inner.get_run_dispatch(run_id, tenant)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestMaintenanceLoopLifecycle:

    def test_third_task_starts_and_cancels_cleanly_in_shutdown(self, db):
        async def main():
            env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                             config=_reaper_config())
            worker = _mk_worker(env)
            await worker.startup()
            try:
                assert worker._maintenance_task is not None
                assert not worker._maintenance_task.done()
            finally:
                await worker.shutdown()
            assert worker._maintenance_task.done()
            assert worker._maintenance_task.cancelled()

        asyncio.run(main())

    def test_disabled_knob_starts_no_task(self, db):
        async def main():
            env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                             config=_reaper_config())
            config = AgentSwarmConfig(
                orchestration=_reaper_config().orchestration,
                maintenance=AgentSwarmMaintenanceConfig(enabled=False),
            )
            worker = _mk_worker(env, config)
            await worker.startup()
            assert worker._maintenance_task is None
            await worker.shutdown()

        asyncio.run(main())

    def test_worker_without_repo_deps_hosts_no_task(self, db):
        async def main():
            env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                             config=_reaper_config())
            worker = AgentSwarmWorker(
                config=env.cfg, handler=env.handler, dispatch_repo=env.dispatch_repo,
            )
            await worker.startup()
            assert worker._maintenance_task is None
            await worker.shutdown()

        asyncio.run(main())

    @pytest.mark.parametrize("sweep_delay", [0.0, 0.35])
    def test_reaper_sweeps_on_its_own_cadence(self, db, monkeypatch, sweep_delay):
        # A slow executor must not make the test shut down before a sweep commits.
        sweep = AgentSwarmWorker._sweep_once
        sweep_completed = asyncio.Event()

        async def delayed_sweep(worker):
            await asyncio.sleep(sweep_delay)
            acted = await sweep(worker)
            if acted:
                sweep_completed.set()
            return acted

        monkeypatch.setattr(AgentSwarmWorker, "_sweep_once", delayed_sweep)
        env = _build_env(
            db, [], FakeFactory(), config=_reaper_config(),
            llm=RepeatingLLMProvider(
                "{\"kind\": \"wait\", \"refs\": [\"ghost\"], \"mode\": \"all\"}"),
        )
        run = _aged_run(2_000)
        env.run_repo.create(run)   # queue orphan: RUNNING run, no dispatch row

        async def main():
            import dataclasses
            orch = dataclasses.replace(
                # poll parked far away: only the maintenance path may act
                # inside the wait window, so the dispatch row stays READY.
                _reaper_config().orchestration,
                poll_interval=60.0, poll_jitter=0.0,
            )
            config = AgentSwarmConfig(
                orchestration=orch,
                drain=AgentSwarmDrainConfig(grace_seconds=0.05),
                maintenance=AgentSwarmMaintenanceConfig(
                    reaper_interval_seconds=0.02),
            )
            worker = _mk_worker(env, config)
            await worker.startup()
            try:
                await asyncio.wait_for(sweep_completed.wait(), timeout=5.0)
            finally:
                await worker.shutdown()

        asyncio.run(main())

        assert len(_dispatch_rows(db, run.run_id)) == 1


class TestQueueOrphanReenqueue:

    def test_orphan_without_job_row_is_reenqueued_with_guard_event(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        run = _aged_run(2_000)
        env.run_repo.create(run)
        worker = _mk_worker(env)

        acted = asyncio.run(worker._sweep_once())

        assert acted == 1
        rows = _dispatch_rows(db, run.run_id)
        assert len(rows) == 1
        assert rows[0]["status"] == "READY"
        assert rows[0]["claim_epoch"] == 0
        events = _stuck_orphan_events(env, run)
        assert [e.details for e in events] == [{"reason": "orphan"}]
        # The revived row is a normally claimable dispatch.
        claimed = env.dispatch_repo.claim_batch("reclaimer", None, 1, 60)
        assert [c["run_id"] for c in claimed] == [run.run_id]

    def test_terminal_job_under_running_run_is_revived(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        run = _aged_run(2_000)
        env.run_repo.create(run)
        env.dispatch_repo.enqueue(run_id=run.run_id, tenant=TENANT,
                             deadline_seconds=3600)
        claim = env.dispatch_repo.claim_batch("doomed", None, 1, 60)[0]
        assert env.dispatch_repo.complete(run.run_id, run.tenant, "doomed",
                                     claim["claim_epoch"])

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 1
        rows = _dispatch_rows(db, run.run_id)
        assert len(rows) == 1
        assert rows[0]["status"] == "READY"
        # Revival bumped the epoch: pre-terminal-era fenced writes can
        # never land against the revived row.
        assert rows[0]["claim_epoch"] == claim["claim_epoch"] + 1
        assert rows[0]["reclaims"] == 0
        assert rows[0]["progress_marker"] == -1
        assert _stuck_orphan_events(env, run)

    def test_reachable_dispatch_rows_are_left_alone(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        run = _aged_run(2_000)
        env.run_repo.create(run)
        env.dispatch_repo.enqueue(run_id=run.run_id, tenant=TENANT,
                             deadline_seconds=3600)

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 0
        # READY (ready_at future-proofed by the claim predicates) stays
        # untouched; no guard event fired.
        assert _dispatch_rows(db, run.run_id) == [{
            "status": "READY", "claim_epoch": 0, "reclaims": 0,
            "progress_marker": -1,
        }]
        assert _stuck_orphan_events(env, run) == []

    def test_running_row_with_live_lease_is_left_alone(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        run = _aged_run(2_000)
        env.run_repo.create(run)
        env.dispatch_repo.enqueue(run_id=run.run_id, tenant=TENANT,
                             deadline_seconds=3600)
        env.dispatch_repo.claim_batch("owner", None, 1, 60)

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 0
        assert _dispatch_rows(db, run.run_id)[0]["status"] == "LEASED"
        assert _stuck_orphan_events(env, run) == []

    def test_fresh_run_inside_submit_grace_is_skipped(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        run = _aged_run(0)   # inside the one-lease-window submit grace
        env.run_repo.create(run)   # no dispatch row yet — mid-submit shape

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 0
        assert _dispatch_rows(db, run.run_id) == []
        assert _stuck_orphan_events(env, run) == []

    def test_concurrent_sweeps_converge_on_one_job_row(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        run = _aged_run(2_000)
        env.run_repo.create(run)
        worker_a = _mk_worker(env)
        worker_b = _mk_worker(env)

        async def main():
            # Sequential is the honest staging on the shared StaticPool
            # connection: the convergence under proof is entirely DB-side
            # (uk_dispatch_run collision + the loser's CAS refusal), which the
            # second INSERT hits identically after the first commits.
            return await worker_a._requeue_orphan(run), await worker_b._requeue_orphan(run)

        acted_a, acted_b = asyncio.run(main())

        # uk_dispatch_run is the convergence point: exactly one reaper's
        # INSERT won; the loser's collision-CAS matched a live PENDING
        # row (never terminal) and refused to touch it.
        assert acted_a + acted_b == 1
        assert len(_dispatch_rows(db, run.run_id)) == 1
        assert len(_stuck_orphan_events(env, run)) == 1

    def test_one_bad_run_does_not_wedge_the_sweep(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config())
        probed = _aged_run(2_000)
        env.run_repo.create(probed)          # faults first: probe raises
        healthy = _aged_run(2_000)
        env.run_repo.create(healthy)
        worker = _mk_worker(env)
        worker._dispatch_repo = _FlakyProbeJobRepo(env.dispatch_repo,
                                              failing_run_id=probed.run_id)

        acted = asyncio.run(worker._sweep_once())

        assert acted == 1
        assert len(_dispatch_rows(db, probed.run_id)) == 0
        assert _dispatch_rows(db, healthy.run_id)[0]["status"] == "READY"


class TestDeadlineExpiryLeg:

    def _expired_orphan_env(self, db, *, with_job_row: bool):
        env = _build_env(
            db, [], FakeFactory(),
            config=_reaper_config(wall_clock_seconds=0.05),
            llm=RepeatingLLMProvider(
                "{\"kind\": \"wait\", \"refs\": [\"ghost\"], \"mode\": \"all\"}"),
        )
        run = _aged_run(60_000)   # far past the 0.05s wall clock
        env.run_repo.create(run)
        if with_job_row:
            env.dispatch_repo.enqueue(run_id=run.run_id, tenant=TENANT,
                                 deadline_seconds=3600)
            claim = env.dispatch_repo.claim_batch("doomed", None, 1, 60)[0]
            assert env.dispatch_repo.complete(run.run_id, run.tenant, "doomed",
                                         claim["claim_epoch"])
        return env, run

    def test_past_deadline_orphan_goes_fenced_timed_out_releasing_slot(self, db):
        env, run = self._expired_orphan_env(db, with_job_row=False)
        assert env.run_repo.count_active_runs(TENANT) == 1
        worker = _mk_worker(env)

        acted = asyncio.run(worker._sweep_once())

        assert acted == 1
        stored = env.run_repo.get(run.run_id, run.tenant)
        assert stored.status is dm.RunStatus.TIMED_OUT
        assert stored.termination_reason is dm.TerminationReason.WALL_CLOCK
        assert "orphan reaper" in stored.error
        assert stored.ended_at is not None
        # 4.2's contract: the tenant admission slot and the active
        # idempotency key are released by the terminal-write handling.
        assert env.run_repo.count_active_runs(TENANT) == 0
        assert env.run_repo.get_by_idempotency(
            run.active_idempotency_key, run.tenant) is None
        assert stored.active_idempotency_key is None
        assert _stuck_orphan_events(env, run)
        # The reaper provisioned its own fence: exactly one dispatch row.
        rows = _dispatch_rows(db, run.run_id)
        assert len(rows) == 1

    def test_past_deadline_claim_after_forced_run_terminates_via_fast_path(self, db):
        # The fence-provisioning row stays PENDING after the force; a
        # claim must never resurrect the terminal run — the slice's
        # already-terminal fast path completes the dispatch instead.
        env, run = self._expired_orphan_env(db, with_job_row=False)
        worker = _mk_worker(env)
        assert asyncio.run(worker._sweep_once()) == 1

        claimed = env.dispatch_repo.claim_batch("late", None, 1, 60)
        assert len(claimed) == 1
        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, run.tenant, claimed[0]["claim_epoch"],
            worker_id="late",
        ))

        assert outcome == "complete"
        assert env.run_repo.get(run.run_id, run.tenant).status \
            is dm.RunStatus.TIMED_OUT
        assert _dispatch_rows(db, run.run_id)[0]["status"] == "DONE"

    def test_past_deadline_orphan_with_dead_job_row_fences_at_its_epoch(self, db):
        env, run = self._expired_orphan_env(db, with_job_row=True)
        worker = _mk_worker(env)

        acted = asyncio.run(worker._sweep_once())

        assert acted == 1
        stored = env.run_repo.get(run.run_id, run.tenant)
        assert stored.status is dm.RunStatus.TIMED_OUT
        assert stored.termination_reason is dm.TerminationReason.WALL_CLOCK
        # The dead row supplied the fence and keeps its terminal shape.
        assert _dispatch_rows(db, run.run_id) == [{
            "status": "DONE", "claim_epoch": 1, "reclaims": 0,
            "progress_marker": 0,
        }]
        assert len(_stuck_orphan_events(env, run)) == 1

    def test_unexpired_orphan_still_takes_the_reenqueue_leg(self, db):
        env = _build_env(db, [_finish_decision("x")], FakeFactory(),
                         config=_reaper_config(wall_clock_seconds=3600.0))
        run = _aged_run(10_000)
        env.run_repo.create(run)

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 1
        assert env.run_repo.get(run.run_id, run.tenant).status \
            is dm.RunStatus.RUNNING
        assert _dispatch_rows(db, run.run_id)[0]["status"] == "READY"


class _DisposeFactory:
    def __init__(self) -> None:
        self.disposals: list[str] = []

    def destroy_run_agents_bots(self, run, agents) -> list[str]:
        self.disposals.append(str(run.run_id))
        return [str(run.run_id)]


class TestTerminalCleanupReconciliation:
    """The terminal-cleanup leg: a run that is already terminal but whose
    attempt ledger still holds non-DESTROYED rows gets the idempotent
    destroy sweep. This closes the gap where the slice's inline destroy
    never ran (crash between the terminal write and the sweep, or a
    reaper/other terminal path)."""

    def _terminal_run_with_ledger(self, db):
        env = _build_env(db, [_finish_decision("x")], _DisposeFactory(),
                         config=_reaper_config())
        run = _mk_run()
        env.run_repo.create(run)
        env.dispatch_repo.enqueue(run_id=run.run_id, tenant=run.tenant,
                             deadline_seconds=3600)
        claim = env.dispatch_repo.claim_batch("dead", [TENANT], 1, 60)[0]
        env.run_repo.update_status(
            run.run_id, run.tenant, dm.RunStatus.FAILED,
            termination_reason=dm.TerminationReason.ERROR,
            error="crashed before sweep", claim_epoch=claim["claim_epoch"],
        )
        env.attempt_repo.record_agent_attempt_intent(
            run.run_id, run.tenant, dm.AgentId("agent-x"), 1, 1, "bot", "", "x",
        )
        return env, run

    def test_terminal_run_with_live_ledger_row_is_cleaned(self, db):
        env, run = self._terminal_run_with_ledger(db)
        factory = env.runtime._factory
        assert factory.disposals == []

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 1
        assert factory.disposals == [str(run.run_id)]

    def test_already_destroyed_ledger_row_is_not_re_cleaned(self, db):
        env, run = self._terminal_run_with_ledger(db)
        env.attempt_repo.mark_intent_binding_destroyed(
            run.run_id, run.tenant, dm.AgentId("agent-x"), 1,
        )
        factory = env.runtime._factory

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 0
        assert factory.disposals == []
    def test_cleanup_pages_past_runs_whose_cleanup_keeps_failing(
        self, db, monkeypatch,
    ):
        # _DisposeFactory never marks a row DESTROYED, so every run stays
        # actionable: the keyset cursor must still move past each one, clean
        # every run once, and end the pass.
        env, first = self._terminal_run_with_ledger(db)
        second = _mk_run()
        second.status = dm.RunStatus.CANCELLED
        env.run_repo.create(second)
        _seed_ledger_row(db, second)
        monkeypatch.setattr(worker_impl, "_SWEEP_PAGE_SIZE", 1)
        factory = env.runtime._factory

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 2
        assert sorted(factory.disposals) == sorted(
            [str(first.run_id), str(second.run_id)]
        )


class _SettledDisposeFactory(_DisposeFactory):
    """Records the in-run (settled-attempt) leg separately from the
    terminal one, so a test can prove which pass acted."""

    def __init__(self) -> None:
        super().__init__()
        self.settled: list[str] = []

    def destroy_settled_run_bots(self, run) -> list[str]:
        self.settled.append(str(run.run_id))
        return [str(run.run_id)]


class _RecordingDeletePlatform:
    """BotPlatform double: records the destructive calls only."""

    def __init__(self) -> None:
        self.deleted: list[str] = []

    def create_bot(self, *, spec, idempotency_key, owner_id=""):
        return "bot-42"

    def bot_status(self, bot_id, owner_id=""):
        return dm.BotState.READY.value

    def chat(self, bot_id, message, owner_id="", session_key=None,
             cancel_event=None):
        return "{}"

    def delete_bot(self, bot_id, owner_id=""):
        self.deleted.append(str(bot_id))
        return True


def _seed_settled_ledger_row(db, run, *, executor_id="ac_spent",
                             result_status="COMPLETED") -> None:
    """A settled ledger row written directly: the outcome is what makes the
    persona spent, and the fixture's dispatch claim is not needed for it."""
    with db.orm_session() as session:
        session.add(om.AcAgentSwarmAgentAttemptModel(
            tenant=run.tenant, run_id=run.run_id, agent_id="agent-s",
            claim_epoch=1, slice_retry_index=1, executor_kind="bot",
            executor_id=executor_id, executor_name="s",
            binding_state="BOUND", result_status=result_status,
        ))


class TestLiveRunSettledCleanup:
    """The in-run leg: a RUNNING run whose attempt already settled loses that
    persona now, not at run end, and its in-flight and parked personas stay.

    This is the gap the terminal pass cannot cover: the only other destroyer
    is the attempt's own ``finally``, so a failed delete (or a pod gone
    between the result journal and that ``finally``) held a dead bot — device
    and quota included — for the rest of the run.
    """

    def _live_env(self, db, factory):
        env = _build_env(db, [_finish_decision("x")], factory,
                         config=_reaper_config())
        run = _mk_run()
        env.run_repo.create(run)
        env.dispatch_repo.enqueue(run_id=run.run_id, tenant=run.tenant,
                                  deadline_seconds=3600)
        claim = env.dispatch_repo.claim_batch("owner", [TENANT], 1, 60)[0]
        return env, run, claim["claim_epoch"]

    def test_live_run_with_settled_row_is_swept_in_run_not_at_run_end(self, db):
        factory = _SettledDisposeFactory()
        env, run, _epoch = self._live_env(db, factory)
        _seed_settled_ledger_row(db, run)

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 1
        assert factory.settled == [str(run.run_id)]
        # The terminal pass never sees a RUNNING run.
        assert factory.disposals == []

    def test_settled_persona_destroyed_and_live_and_parked_kept(self, db):
        from agentclaw.community.core.agentswarm.repository.agent_attempt import (
            AgentAttemptRepository,
        )
        from agentclaw.community.plugins.local.agentswarm.factory import (
            DefaultSubagentFactory,
        )

        platform = _RecordingDeletePlatform()
        factory = DefaultSubagentFactory(
            llm=None, platform=platform,
            attempt_repo=AgentAttemptRepository(db),
        )
        env, run, epoch = self._live_env(db, factory)
        for agent_id, executor_id, status in (
            ("agent-spent", "ac_spent", "COMPLETED"),
            ("agent-live", "ac_live", None),
            ("agent-parked", "ac_parked", dm.PARKED_ATTEMPT_RESULT_STATUS),
        ):
            assert env.attempt_repo.record_agent_binding(
                run.run_id, run.tenant, dm.AgentId(agent_id), epoch, 1,
                dm.AgentKind.BOT.value, executor_id, "worker") is True
            if status is not None:
                assert env.attempt_repo.record_attempt_result(
                    run.run_id, run.tenant, dm.AgentId(agent_id), epoch, 1,
                    status, None) == 1

        acted = asyncio.run(_mk_worker(env)._sweep_once())

        assert acted == 1
        assert platform.deleted == ["ac_spent"]
        rows = {r["executor_id"]: r for r in env.attempt_repo
                .list_agent_bindings(run.run_id, run.tenant)}
        assert rows["ac_spent"]["binding_state"] == "DESTROYED"
        assert rows["ac_live"]["binding_state"] == "SPAWNED"
        assert rows["ac_parked"]["binding_state"] == "SPAWNED"
        # Converged: nothing left actionable, so the next sweep does nothing.
        assert asyncio.run(_mk_worker(env)._sweep_once()) == 0
        assert platform.deleted == ["ac_spent"]

    def test_parked_only_run_is_never_swept_in_run(self, db):
        factory = _SettledDisposeFactory()
        env, run, _epoch = self._live_env(db, factory)
        _seed_settled_ledger_row(
            db, run, result_status=dm.PARKED_ATTEMPT_RESULT_STATUS)

        assert asyncio.run(_mk_worker(env)._sweep_once()) == 0
        assert factory.settled == []


def _seed_ledger_row(db, run) -> None:
    """A live ledger row written directly: the intent path is fenced by a
    dispatch claim this fixture's second run never took."""
    with db.orm_session() as session:
        session.add(om.AcAgentSwarmAgentAttemptModel(
            tenant=run.tenant, run_id=run.run_id, agent_id="agent-y",
            claim_epoch=1, slice_retry_index=1, executor_kind="bot",
            executor_id="", executor_name="y", binding_state="SPAWNED",
        ))


class _LockCache:
    """Hand-fake CachePlugin lock surface: free, busy or down."""

    def __init__(self, *, busy: bool = False, down: bool = False,
                 release_raises: bool = False, released: bool = True) -> None:
        self.busy = busy
        self.down = down
        self.release_raises = release_raises
        self.release_result = released
        self.acquired: list[tuple[str, int]] = []
        self.released: list[tuple[str, str]] = []

    def acquire_lock_strict(self, lock_key: str, ttl: int = 30):
        if self.down:
            raise CacheLockInfrastructureError("cache down")
        self.acquired.append((lock_key, ttl))
        return None if self.busy else "token-1"

    def release_lock(self, lock_key: str, lock_value: str) -> bool:
        self.released.append((lock_key, lock_value))
        if self.release_raises:
            raise RuntimeError("release failed")
        return self.release_result


class TestSweepLock:
    """The sweep runs under one distributed lock per env: a busy lock skips
    the tick, a cache outage sweeps unlocked (the pre-lock behaviour)."""

    def _env(self, db):
        return TestTerminalCleanupReconciliation()._terminal_run_with_ledger(db)

    def _worker(self, env, cache) -> AgentSwarmWorker:
        return AgentSwarmWorker(
            config=env.cfg, handler=env.handler, dispatch_repo=env.dispatch_repo,
            run_repo=env.run_repo, guard_repo=env.guard_repo,
            attempt_repo=env.attempt_repo, cache=cache,
        )

    def test_free_lock_sweeps_and_releases_its_env_key(self, db):
        env, run = self._env(db)
        cache = _LockCache()

        acted = asyncio.run(self._worker(env, cache)._sweep_once())

        key = f"agentswarm:reaper:{get_current_env()}"
        ttl = int(env.cfg.maintenance.reaper_interval_seconds)
        assert acted == 1
        assert env.runtime._factory.disposals == [str(run.run_id)]
        assert cache.acquired == [(key, ttl)]
        assert cache.released == [(key, "token-1")]

    def test_busy_lock_skips_the_tick(self, db):
        env, _run = self._env(db)
        cache = _LockCache(busy=True)

        acted = asyncio.run(self._worker(env, cache)._sweep_once())

        assert acted == 0
        assert env.runtime._factory.disposals == []
        assert cache.released == []

    def test_cache_outage_sweeps_unlocked(self, db):
        env, run = self._env(db)
        cache = _LockCache(down=True)

        acted = asyncio.run(self._worker(env, cache)._sweep_once())

        assert acted == 1
        assert env.runtime._factory.disposals == [str(run.run_id)]
        assert cache.released == []

    def test_failed_release_does_not_fail_the_sweep(self, db):
        env, _run = self._env(db)
        cache = _LockCache(release_raises=True)

        assert asyncio.run(self._worker(env, cache)._sweep_once()) == 1

    def test_one_shared_cache_lets_only_the_lock_holder_sweep(self, db):
        env, run = self._env(db)
        cache = MemoryCachePlugin()
        held = cache.acquire_lock_strict(f"agentswarm:reaper:{get_current_env()}", 60)

        assert asyncio.run(self._worker(env, cache)._sweep_once()) == 0
        cache.release_lock(f"agentswarm:reaper:{get_current_env()}", held)
        assert asyncio.run(self._worker(env, cache)._sweep_once()) == 1
        assert env.runtime._factory.disposals == [str(run.run_id)]


def _reaper_lines(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records
        if "[agentswarm][worker] reaper" in r.getMessage()
    ]


class TestSweepLockLogging:
    """One line per tick says what the lock did, under its key, and a sweep
    that ran is bracketed by start/finish lines inside the held lock."""

    def _worker(self, env, cache) -> AgentSwarmWorker:
        return TestSweepLock()._worker(env, cache)

    def _env(self, db):
        return TestSweepLock()._env(db)

    def test_sweep_runs_only_between_acquire_and_release(self, db, caplog):
        env, _run = self._env(db)
        key = f"agentswarm:reaper:{get_current_env()}"

        with caplog.at_level(logging.INFO, logger="agentswarm"):
            asyncio.run(self._worker(env, _LockCache())._sweep_once())

        lines = _reaper_lines(caplog)
        assert [line.split(" key=")[0] for line in lines] == [
            "[agentswarm][worker] reaper lock acquired",
            "[agentswarm][worker] reaper sweep started",
            "[agentswarm][worker] reaper sweep finished",
            "[agentswarm][worker] reaper lock released",
        ]
        assert all(f"key={key}" in line for line in lines)
        assert "locked=True acted=1" in lines[2]

    def test_busy_lock_logs_the_skip_and_no_sweep(self, db, caplog):
        env, _run = self._env(db)

        with caplog.at_level(logging.INFO, logger="agentswarm"):
            asyncio.run(self._worker(env, _LockCache(busy=True))._sweep_once())

        lines = _reaper_lines(caplog)
        assert len(lines) == 1
        assert "reaper lock held elsewhere" in lines[0]

    def test_outage_logs_an_unlocked_sweep(self, db, caplog):
        env, _run = self._env(db)

        with caplog.at_level(logging.INFO, logger="agentswarm"):
            asyncio.run(self._worker(env, _LockCache(down=True))._sweep_once())

        lines = _reaper_lines(caplog)
        assert "reaper lock unavailable" in lines[0]
        assert "locked=False" in lines[1] and "sweep started" in lines[1]

    def test_unreleased_lock_is_reported_with_both_causes(self, db, caplog):
        env, _run = self._env(db)

        with caplog.at_level(logging.INFO, logger="agentswarm"):
            asyncio.run(
                self._worker(env, _LockCache(released=False))._sweep_once()
            )

        assert (
            "reaper lock not released (lease expired or cache error)"
            in _reaper_lines(caplog)[-1]
        )
