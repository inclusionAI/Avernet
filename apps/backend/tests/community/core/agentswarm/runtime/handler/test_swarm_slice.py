"""Slice-level integration tests for SwarmRunHandler (task 10.7 Stage A core):
end-to-end decide -> spawn -> drain -> result -> terminal with a real _TestDB,
scripted StubLLMProvider decisions, and a hand-fake SubagentFactory.

Covers 3.10 (result persistence precedes terminal publish), 4.7b/D42
(schema validation), 6.1b/D24 (completed subagents never re-run),
D16/D34 (slice-lost retry + resume), D31 (result XOR via artifact routing).
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import json
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from contextlib import contextmanager

from agentclaw.community.core.base import Base
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.repository import registry as om
from agentclaw.community.core.agentswarm.repository.agent import AgentRepository
from agentclaw.community.core.agentswarm.repository.agent_attempt import (
    AgentAttemptRepository,
)
from agentclaw.community.core.agentswarm.repository.guard import GuardEventRepository
from agentclaw.community.core.agentswarm.repository.run_dispatch import RunDispatchRepository
from agentclaw.community.core.agentswarm.repository.message import MessageRepository
from agentclaw.community.core.agentswarm.repository.agent_result import AgentResultRepository
from agentclaw.community.core.agentswarm.repository.round import RoundRepository
from agentclaw.community.core.agentswarm.repository.run import RunRepository
from agentclaw.community.core.agentswarm.config.settings import (
    AgentSwarmConfig, AgentSwarmOrchestrationConfig,
)
from agentclaw.community.core.agentswarm.orchestration.orchestrator import (
    Orchestrator,
)
from agentclaw.community.core.agentswarm.orchestration.guards import GuardService
from agentclaw.community.core.agentswarm.orchestration.termination import (
    TerminationEvaluator,
)
from agentclaw.community.core.agentswarm.orchestration.decision_parser import (
    DecisionParser,
)
from agentclaw.community.plugins.local.agentswarm.llm_stub import StubLLMProvider
from agentclaw.community.core.agentswarm.runtime.pool import (
    SubagentRuntime,
)
from agentclaw.community.core.agentswarm.runtime.handler import (
    SwarmRunHandler,
)

TENANT = dm.TenantId("tenant-a")
WORKER = "worker-1"


class _TestDB:
    def __init__(self, engine):
        self._factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        # StaticPool shares one DBAPI connection across lease and slice threads.
        # Match SqliteDB: serialize each entire transaction, including cleanup.
        self._session_lock = threading.RLock()

    @contextmanager
    def orm_session(self):
        with self._session_lock:
            db = self._factory()
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()


def test_test_db_concurrent_commit_does_not_commit_rolled_back_session():
    engine = create_engine(
        "sqlite:///:memory:", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    database = _TestDB(engine)
    with database.orm_session() as session:
        session.execute(text("CREATE TABLE transaction_probe (id INTEGER PRIMARY KEY)"))
    attempted = threading.Event()

    def commit_second():
        attempted.set()
        with database.orm_session() as session:
            session.execute(text("INSERT INTO transaction_probe VALUES (2)"))

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(ValueError, match="rollback first"):
                with database.orm_session() as session:
                    session.execute(text("INSERT INTO transaction_probe VALUES (1)"))
                    future = pool.submit(commit_second)
                    assert attempted.wait(2)
                    try:
                        future.result(timeout=0.2)
                    except FutureTimeoutError:
                        pass  # The concurrent transaction waits for this rollback.
                    raise ValueError("rollback first")
            future.result(timeout=2)
        with database.orm_session() as session:
            rows = session.execute(text("SELECT id FROM transaction_probe ORDER BY id")).scalars().all()
        assert rows == [2]
    finally:
        engine.dispose()


@pytest.fixture()
def db():
    # The slice path offloads repo calls via asyncio.to_thread, so the
    # engine must share one connection across threads (convention from
    # test_durable_exec / the local database plugin).
    engine = create_engine(
        "sqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine, tables=[m.__table__ for m in om.ALL_MODELS])
    yield _TestDB(engine)
    engine.dispose()


class FakeArtifactStore:
    def __init__(self) -> None:
        self.records: dict[str, str] = {}

    def put(self, key, content):
        self.records[key] = content
        return True

    def put_file(self, key, local_path):
        return False

    def delete(self, key):
        return self.records.pop(key, None) is not None

    def get(self, key):
        return self.records.get(key)


class FakeSubagent:
    def __init__(self, name: str, outputs: list, side_effects: list,
                 gate: asyncio.Event | None, tracker: dict, start: int = 0) -> None:
        self.name = name
        self._outputs = outputs
        self._side_effects = side_effects
        self._gate = gate
        self._tracker = tracker
        self._index = start

    async def setup(self) -> None:
        self._tracker["setup"] = self._tracker.get("setup", 0) + 1

    async def teardown(self) -> None:
        self._tracker["teardown"] = self._tracker.get("teardown", 0) + 1

    async def halt(self) -> None:
        await self.teardown()

    async def run_task(self, envelope: dm.TaskEnvelope) -> dm.SubagentResult:
        output = self._outputs[self._index % len(self._outputs)]
        self._side_effects.append((self.name, output))
        if self._gate is not None:
            await self._gate.wait()
        return dm.SubagentResult(output=output)


class FakeFactory:
    """Hand-fake SubagentFactory: name -> scripted outputs, create/run_tracker.

    The runtime builds a fresh subagent per attempt (fresh-context-per-attempt,
    4.4), so the per-name script cursor advances on factory.create — that is
    what makes a flaky ("first bad, then good") fake possible.
    """

    def __init__(self, scripts: dict[str, list] | None = None,
                 gate: asyncio.Event | None = None) -> None:
        self.scripts = scripts or {}
        self.creates: dict[str, int] = {}
        self.run_effects: list[tuple[str, object]] = []
        self.gate = gate
        self.tracker: dict[str, int] = {}

    def create(self, spec: dm.AgentSpec, run: dm.Run,
                 agent_id: dm.AgentId | None = None,
                 attempt: int = 1):
        seen = self.creates.get(spec.name, 0)
        self.creates[spec.name] = seen + 1
        return FakeSubagent(
            name=spec.name,
            outputs=self.scripts.get(spec.name, [{"did": spec.name}]),
            side_effects=self.run_effects,
            gate=self.gate,
            tracker=self.tracker,
            start=seen,
        )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _mk_run(goal="swarm goal") -> dm.Run:
    return dm.Run(
        run_id=dm.RunId(uuid.uuid4().hex),
        tenant=TENANT,
        goal=goal,
        agent_catalog=(
            dm.AgentSpec(name="a1", role="research"),
            dm.AgentSpec(name="a2", role="research"),
            dm.AgentSpec(name="sl1", role="research"),
        ),
        provider=dm.ProviderKind("stub"),
        request_metadata=dm.RequestMetadata(),
        status=dm.RunStatus.RUNNING,
        started_at=dm.EpochMillis(_now_ms()),
    )


def _with_policy(run, policy: str):
    """Name the failure policy a case exercises instead of inheriting it.

    The deployment default is ``continue``, so a case about fail-fast has to
    ask for fail-fast — and a case about tolerance has to ask for that.
    """
    run.run_options = dm.RunOptions(agent_failure_policy=policy)
    run.run_options.to_metadata(run.request_metadata)
    return run


def _spawn_decision(name, objective, schema=None, key=None) -> str:
    agent = {"name": name, "objective": objective}
    if schema is not None:
        agent["output_schema"] = schema
    if key is not None:
        agent["key"] = key
    return json.dumps({"kind": "spawn_agent", "agents": [agent]})


def _wait_decision(*refs) -> str:
    return json.dumps({"kind": "wait", "refs": list(refs), "mode": "all"})


def _spin_ref(env, run: dm.Run, name: str = "ghost") -> None:
    # A permanently-unsatisfied wait ref WITH a row: a resultless KILLED agent
    # is neither respawned by rehydrate (not QUEUED/RUNNING) nor fail-fast
    # (not FAILED), so _await_refs blocks to the slice budget. The post-fix
    # spin driver: a never-spawned name would now YIELD instead of spinning.
    env.agent_repo.create(dm.Agent(
        agent_id=dm.AgentId(uuid.uuid4().hex), run_id=run.run_id,
        tenant=run.tenant, parent_agent_id=None, depth=0, name=name,
        role=f"goal-{name}", kind=dm.AgentKind.LLM,
        task_spec=dm.TaskEnvelope(
            name=name, objective=f"goal-{name}", output_schema={},
            boundaries="", parent_goal=run.goal,
        ),
        spawn_round=0, status=dm.AgentStatus.KILLED, attempts=0,
        idempotency_key=dm.IdempotencyKey(uuid.uuid4().hex), output={},
    ))


def _finish_decision(answer) -> str:
    return json.dumps({"kind": "finish", "answer": answer})


def _config(**overrides) -> AgentSwarmConfig:
    orch = AgentSwarmOrchestrationConfig(
        slice_max_seconds=8.0,
        slice_interval=0.0,
        orchestrator_turn_interval=0.01,
        agent_max_attempts=3,
        max_width=8,
    )
    if overrides:
        import dataclasses
        orch = dataclasses.replace(orch, **overrides)
    return AgentSwarmConfig(orchestration=orch, message_retention_tail=50)


class RepeatingLLMProvider:
    """Hand-fake LLMProvider that always answers with one scripted decision
    (StubLLMProvider falls back to a default finish once its script is
    exhausted, which would terminate runs the loop needs to keep running).
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    async def complete(self, request):
        self.calls += 1
        return dm.CompletionResponse(
            text=self.text,
            model=dm.ModelId("repeat"),
            token_usage=dm.TokenUsage(),
            finish_reason=dm.FinishReason.STOP,
        )


def _build_env(db, script: list[str], factory: FakeFactory, *,
               config: AgentSwarmConfig | None = None,
               artifact_store: FakeArtifactStore | None = None,
               inline_threshold: int = 16384,
               llm=None,
               termination: TerminationEvaluator | None = None,
               ledger_runtime: bool = False) -> SimpleNamespace:
    cfg = config or _config()
    run_repo = RunRepository(db)
    agent_repo = AgentRepository(db)
    message_repo = MessageRepository(db)
    result_repo = AgentResultRepository(db)
    round_repo = RoundRepository(db)
    guard_repo = GuardEventRepository(db)
    dispatch_repo = RunDispatchRepository(db)
    attempt_repo = AgentAttemptRepository(db)
    llm = llm or StubLLMProvider(script=script)
    orchestrator = Orchestrator(
        llm=llm,
        parser=DecisionParser(),
        guards=GuardService(max_width=cfg.orchestration.max_width,
                            max_depth=cfg.orchestration.max_depth),
        config=cfg,
    )
    termination = termination or TerminationEvaluator()
    binding_store = None
    if ledger_runtime:
        # Production composition: the pool journal is ledger-backed, so its
        # reads (lifetime ordinal, spent attempt budget) are live.
        from agentclaw.community.core.agentswarm.runtime.store import SliceStore

        binding_store = SliceStore(
            cfg, agent_repo, message_repo, result_repo, round_repo,
            lost_probe=lambda: False, attempt_repo=attempt_repo,
        )
    runtime = SubagentRuntime(
        factory=factory,
        artifact_store=artifact_store,
        max_width=cfg.orchestration.max_width,
        max_attempts=cfg.orchestration.agent_max_attempts,
        per_task_timeout=cfg.orchestration.per_attempt_timeout,
        artifact_inline_threshold=inline_threshold,
        binding_store=binding_store,
    )
    handler = SwarmRunHandler(
        config=cfg, orchestrator=orchestrator, runtime=runtime,
        run_repo=run_repo, agent_repo=agent_repo, message_repo=message_repo,
        result_repo=result_repo, round_repo=round_repo, guard_repo=guard_repo,
        dispatch_repo=dispatch_repo, termination=termination, guards=GuardService(),
    )
    return SimpleNamespace(
        cfg=cfg, run_repo=run_repo, agent_repo=agent_repo,
        message_repo=message_repo, result_repo=result_repo, round_repo=round_repo,
        guard_repo=guard_repo, dispatch_repo=dispatch_repo, llm=llm,
        orchestrator=orchestrator, runtime=runtime, handler=handler,
        attempt_repo=attempt_repo,
    )


def _enqueue_and_claim(env, run: dm.Run) -> dict:
    env.run_repo.create(run)
    env.dispatch_repo.enqueue(run_id=run.run_id, tenant=TENANT, deadline_seconds=3600)
    return env.dispatch_repo.claim_batch(WORKER, [TENANT], 1, 60)[0]


def _dispatch_row(db, run_id):
    with db.orm_session() as session:
        row = session.execute(
            select(om.AcAgentSwarmRunDispatchModel).where(
                om.AcAgentSwarmRunDispatchModel.run_id == run_id,
            )
        ).scalar_one()
        return {
            "status": row.status,
            "claim_epoch": row.claim_epoch,
            "reclaims": row.reclaims,
            "last_error": row.last_error,
        }


class TestEndToEndSlice:
    def test_spawn_wait_finish_converges_with_full_persistence(self, db):
        script = [
            _spawn_decision("a1", "goal-a1", {"type": "object"}),
            _spawn_decision("a2", "goal-a2"),
            _wait_decision("a1", "a2"),
            _finish_decision("the answer"),
        ]
        store = FakeArtifactStore()
        factory = FakeFactory(scripts={
            "a1": [{"n": 1}],
            "a2": [{"blob": "x" * 80}],
        })
        env = _build_env(db, script, factory, artifact_store=store,
                         inline_threshold=20)
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.termination_reason == dm.TerminationReason.FINISH
        assert stored.final_answer == "the answer"
        assert stored.ended_at is not None

        results = env.result_repo.list_by_run(run.run_id, TENANT)
        assert len(results) == 2
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert all(s.payload is None or s.artifact_key is None for s in results)
        assert all(s.payload is not None or s.artifact_key is not None for s in results)
        inline = next(s for s in results if s.payload is not None)
        assert inline.payload == {"n": 1}
        spilled = next(s for s in results if s.artifact_key is not None)
        assert spilled.artifact_key in store.records
        assert all(
            agent.status is dm.AgentStatus.COMPLETED
            for agent in agents
        )
        assert all(agent.attempts == 1 for agent in agents)

        rounds = env.round_repo.list_by_run(run.run_id, TENANT)
        assert [r.stage_index for r in rounds] == [0, 1]
        assert rounds[0].stage_index < rounds[1].stage_index
        assert len(rounds[0].cohort_agent_ids) == 1
        assert len(rounds[1].cohort_agent_ids) == 1
        assert {c for r in rounds for c in r.cohort_agent_ids} == {
            a.agent_id for a in agents
        }

        decision_msgs = env.message_repo.list_by_agent(
            run.run_id, dm.AgentId(run.run_id), TENANT,
        )
        assert [m.role for m in decision_msgs] == (
            [dm.MessageRole.USER, dm.MessageRole.DECISION] * 4
        )
        decisions = [m.content for m in decision_msgs
                     if m.role == dm.MessageRole.DECISION]
        assert [d["kind"] for d in decisions] == [
            "spawn_agent", "spawn_agent", "wait", "finish",
        ]
        for agent in agents:
            history = env.message_repo.list_by_agent(
                run.run_id, agent.agent_id, TENANT,
            )
            assert len(history) == 1
            assert history[0].role is dm.MessageRole.ASSISTANT

        assert env.guard_repo.list_by_run(run.run_id, TENANT) == []
        dispatch = _dispatch_row(db, run.run_id)
        assert dispatch["status"] == "DONE"

    def test_wait_any_satisfied_by_single_result(self, db):
        script = [
            _spawn_decision("a1", "goal-any-1"),
            _spawn_decision("a2", "goal-any-2"),
            _wait_decision_shorthand_any("a1", "a2"),
            _finish_decision("any done"),
        ]
        factory = FakeFactory()
        env = _build_env(db, script, factory)
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))
        assert outcome == "complete"
        assert env.run_repo.get(run.run_id, TENANT).final_answer == "any done"

    def test_empty_refs_wait_covers_the_whole_in_flight_cohort(self, db):
        # The reply a wave-based body earns right after its cohort returned:
        # nothing left to name, so it says "wait" with an empty ref list.
        # That must wait for every agent still in flight, not for nothing.
        script = [
            _spawn_decision("a1", "goal-empty-1"),
            _spawn_decision("a2", "goal-empty-2"),
            _wait_decision(),
            _finish_decision("cohort settled"),
        ]
        env = _build_env(db, script, FakeFactory())
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "cohort settled"
        # Both results were routed BEFORE the finish: the wait really blocked.
        assert len(env.result_repo.list_by_run(run.run_id, TENANT)) == 2

    def test_empty_refs_wait_with_nothing_in_flight_yields_the_turn(self, db):
        # Nothing to wait for must not abort the run and must not spin: the
        # turn is yielded so the next decision can spawn or finish, and the
        # run's own no-progress breaker bounds a body that keeps saying it.
        script = [
            _wait_decision(),
            _spawn_decision("a1", "goal-after-yield"),
            _wait_decision(),
            _finish_decision("spawned after the yield"),
        ]
        env = _build_env(db, script, FakeFactory())
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "spawned after the yield"
        decisions = [
            m.content for m in env.message_repo.list_by_agent(
                run.run_id, dm.AgentId(run.run_id), TENANT,
            )
            if m.role == dm.MessageRole.DECISION
        ]
        assert [d["kind"] for d in decisions] == [
            "wait", "spawn_agent", "wait", "finish",
        ]


def _wait_decision_shorthand_any(*refs) -> str:
    return json.dumps({"kind": "wait", "refs": list(refs), "mode": "any"})


class TestCongestedBatchNoProgress:
    def test_rejected_batches_continue_until_evaluator_declares_no_progress(self, db):
        # P0-8 contract: a fully guard-rejected batch (here: dedupe, the
        # spawned objective already exists) never terminalizes the run at
        # the first rejection; the slice keeps deciding and only the
        # turn-based no-progress evaluator (flat routed-result streak)
        # ends the run.
        factory = FakeFactory()
        llm = RepeatingLLMProvider(_spawn_decision("a1", "goal-cong"))
        env = _build_env(db, [], factory, llm=llm)
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.NO_PROGRESS
        dedupes = [
            g for g in env.guard_repo.list_by_run(run.run_id, TENANT)
            if g.kind is dm.GuardKind.DEDUPE_REJECT
        ]
        assert len(dedupes) >= 3
        # the first accepted spawn completed and routed its result
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert len(agents) == 1
        assert agents[0].status is dm.AgentStatus.COMPLETED
        assert env.result_repo.list_by_run(run.run_id, TENANT)


class TestSliceLostMidFlight:
    def test_no_result_no_terminate_dispatch_pending_resume_ok(self, db):
        script = [_spawn_decision("sl1", "goal-sl1"), _wait_decision("sl1")]
        gate = asyncio.Event()
        factory = FakeFactory(scripts={"sl1": [{"blocked": True}]}, gate=gate)
        env = _build_env(db, script, factory)
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        async def main():
            task = asyncio.create_task(env.handler.handle_slice(
                run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
            ))
            for _ in range(200):
                if factory.creates.get("sl1"):
                    break
                await asyncio.sleep(0.01)
            env.handler.set_slice_lost(True, run.run_id)
            outcome = await task
            assert outcome == "retry"

        asyncio.run(main())

        assert env.result_repo.list_by_run(run.run_id, TENANT) == []
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert len(agents) == 1
        assert agents[0].status is not dm.AgentStatus.COMPLETED
        dispatch = _dispatch_row(db, run.run_id)
        assert dispatch["status"] == "READY"
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.RUNNING

        gate.set()
        resume_script = [_wait_decision("sl1"), _finish_decision("resumed")]
        env.llm.set_script(resume_script)
        reclaimer = env.dispatch_repo.claim_batch(WORKER, [TENANT], 1, 60)[0]
        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, reclaimer["claim_epoch"], worker_id=WORKER,
        ))
        assert outcome == "complete"
        results = env.result_repo.list_by_run(run.run_id, TENANT)
        assert len(results) == 1
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "resumed"
        resumed_agent = env.agent_repo.get(run.run_id, results[0].source_agent_id,
                                           TENANT)
        assert resumed_agent.status is dm.AgentStatus.COMPLETED
        assert resumed_agent.agent_id == agents[0].agent_id


class TestOutputSchemaValidation:
    def test_schema_invalid_output_retried_then_completed(self, db):
        script = [
            _spawn_decision("a1", "goal-flaky", {"type": "object"}),
            _wait_decision("a1"),
            _finish_decision("schema ok"),
        ]
        factory = FakeFactory(scripts={"a1": ["not an object", {"ok": True}]})
        env = _build_env(db, script, factory)
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))
        assert outcome == "complete"
        results = env.result_repo.list_by_run(run.run_id, TENANT)
        assert len(results) == 1
        assert results[0].payload == {"ok": True}
        agent = env.agent_repo.get(run.run_id, results[0].source_agent_id, TENANT)
        assert agent.status is dm.AgentStatus.COMPLETED
        assert agent.attempts == 2
        assert factory.run_effects.count(("a1", "not an object")) == 1
        assert factory.run_effects.count(("a1", {"ok": True})) == 1

    def test_schema_invalid_output_fails_after_attempts(self, db):
        script = [
            _spawn_decision("a1", "goal-bad-schema", {"type": "object"}),
            _wait_decision("a1"),
            _finish_decision("never reached"),
        ]
        factory = FakeFactory(scripts={"a1": ["still not an object"]})
        # This case verifies terminal fail-fast after the retry budget is
        # exhausted.  It does not exercise slice expiry, so keep the normal
        # slice budget; a 300 ms wall-clock deadline can expire first on a
        # loaded CI runner and turn the expected failure into a reschedule.
        config = _config(agent_max_attempts=2)
        env = _build_env(db, script, factory, config=config)
        run = _with_policy(_mk_run(), "fail_run")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        # The failed agent blocks the awaited ref and can never grow a
        # result, so the wait aborts the whole run terminally (fail-fast)
        # instead of parking the slice to its budget.
        assert outcome == "fail"
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert len(agents) == 1
        assert agents[0].status is dm.AgentStatus.FAILED
        assert agents[0].attempts == 2
        assert agents[0].error.startswith("schema_validation:")
        assert env.result_repo.list_by_run(run.run_id, TENANT) == []
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.ERROR
        assert agents[0].agent_id in (stored.error or "")

    def test_malformed_schema_is_non_retryable(self, db):
        # A string schema is rejected at the parse boundary (repair-able);
        # this pins the runtime's own D42 layer via a dict schema that is
        # still invalid jsonschema — it parses, then fails check_schema.
        script = [
            _spawn_decision("a1", "goal-malformed", {"type": 123}),
            _wait_decision("a1"),
        ]
        factory = FakeFactory(scripts={"a1": [{"anything": 1}]})
        env = _build_env(db, script, factory,
                         config=_config(agent_max_attempts=3))
        run = _with_policy(_mk_run(), "fail_run")
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))
        # The agent fails without a result; the wait on it aborts the run
        # through the fail-fast path rather than parking to the budget.
        assert outcome == "fail"
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert agents[0].status is dm.AgentStatus.FAILED
        assert agents[0].error == "envelope_schema_invalid"
        assert agents[0].attempts == 1
        assert env.run_repo.get(run.run_id, TENANT).status is dm.RunStatus.FAILED
        # The executor never even ran: a malformed envelope is a config error.
        assert factory.run_effects == []


class TestLoopStaysLiveDuringSlowWrites:
    """2.1 offload contract: slice-path repo calls run in a to_thread worker,
    so the worker loop keeps heartbeating/drain-checking while a write is
    blocked mid-DB. If a repo call ever moves back onto the loop thread,
    the ticker below starves for the whole blocked write and this fails.
    """

    def test_ticker_keeps_ticking_while_a_repo_write_blocks(self, db):
        script = [
            _spawn_decision("a1", "goal-liveness"),
            _wait_decision("a1"),
            _finish_decision("liveness done"),
        ]
        factory = FakeFactory(scripts={"a1": [{"ok": True}]})
        env = _build_env(db, script, factory)
        run = _mk_run()
        claim = _enqueue_and_claim(env, run)

        original_create = env.agent_repo.create
        write_started = threading.Event()

        def slow_create(agent):
            write_started.set()
            time.sleep(1.5)
            return original_create(agent)

        env.agent_repo.create = slow_create

        async def main():
            ticks: list[float] = []
            stop = asyncio.Event()

            async def ticker():
                while not stop.is_set():
                    ticks.append(time.monotonic())
                    await asyncio.sleep(0.05)

            slice_task = asyncio.create_task(env.handler.handle_slice(
                run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
            ))
            ticker_task = asyncio.create_task(ticker())
            while not write_started.is_set():
                await asyncio.sleep(0.005)
            # The slow agent-row write is now blocking its to_thread worker
            # for 1.5s; watch the loop tick across that window.
            block_started = time.monotonic()
            await asyncio.sleep(1.0)
            stopped = time.monotonic()
            stop.set()
            outcome = await slice_task
            await ticker_task
            return outcome, [t for t in ticks if block_started < t < stopped]

        outcome, ticks_during_blocked_write = asyncio.run(main())

        assert outcome == "complete"
        assert run.run_id and env.agent_repo.list_by_run(run.run_id, TENANT)
        # ~0.05s cadence over a 1.0s window of a still-blocked write: a
        # stalled loop (the pre-offload behavior) records zero ticks.
        assert len(ticks_during_blocked_write) >= 5

class TestMidSliceCancel:
    """A cancel landing after the claim snapshot must terminalize between
    turns — no second cohort spawns while the run is being cancelled."""

    def test_mid_slice_cancel_stops_next_turn_and_terminalizes(self, db):
        script = [_spawn_decision("a1", "goal-a1"), _spawn_decision("a2", "goal-a2")]
        factory = FakeFactory(scripts={"a1": [], "a2": []})
        late_llm = _LateCancelLLM(script)
        env = _build_env(db, script, factory, llm=late_llm)
        run = _mk_run(goal="mid-slice cancel")
        late_llm.arm(env.dispatch_repo, run.run_id, TENANT)
        claim = _enqueue_and_claim(env, run)

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, claim["claim_epoch"], worker_id=WORKER,
        ))

        assert outcome == "complete"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.CANCELLED
        assert stored.termination_reason is dm.TerminationReason.CANCELLED
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert [a.name.split("_", 1)[0] for a in agents] == ["a1"]
        assert _dispatch_row(db, run.run_id)["status"] == "DONE"


class _LateCancelLLM:
    """StubLLMProvider battery that flips the durable cancel flag right
    after the first decision, so the cancel lands mid-slice (between
    turns), after the claim-time snapshot already said no."""

    def __init__(self, script: list[str]) -> None:
        from agentclaw.community.plugins.local.agentswarm.llm_stub import (
            StubLLMProvider,
        )
        self._inner = StubLLMProvider(script=script)
        self._armed = None

    def arm(self, dispatch_repo, run_id, tenant) -> None:
        self._armed = (dispatch_repo, run_id, tenant)

    async def complete(self, request):
        response = await self._inner.complete(request)
        if self._armed is not None and self._inner.call_count == 1:
            dispatch_repo, run_id, tenant = self._armed
            assert dispatch_repo.request_cancel(run_id, tenant)
        return response


class TestLifetimeAttemptBudget:
    """The attempt budget is per agent per RUN, not per slice.

    This is the PRE shape: a slice dies mid-flight without recording an
    attempt outcome, the reclaimer starts a new slice, and rehydrate revives
    the still-RUNNING agent. With the budget counted per slice the agent
    minted a fresh persona on every claim (six in 70 minutes, all visible as
    ACTIVE bots). The ledger now carries the spent budget across claims, so
    the resumed slice fails the agent instead of provisioning again.
    """

    def test_resumed_agent_with_a_spent_budget_fails_fast(self, db):
        # Rehydration already schedules the interrupted agent. If it fails
        # before the first turn, another spawn decision can legally dispatch
        # a new agent for the dead objective. Wait on the original agent to
        # test its lifetime budget independently of worker scheduling.
        script = [_wait_decision("a1")]
        factory = FakeFactory(scripts={"a1": [{"did": "a1"}]})
        config = _config(agent_max_attempts=3)
        env = _build_env(db, script, factory, config=config, ledger_runtime=True)
        run = _with_policy(_mk_run(), "fail_run")
        claim = _enqueue_and_claim(env, run)
        epoch = claim["claim_epoch"]
        # A crashed slice left the agent RUNNING and three provisionings in
        # the ledger — one of every shape a hard death can leave behind.
        agent = dm.Agent(
            agent_id=dm.AgentId(uuid.uuid4().hex), run_id=run.run_id,
            tenant=run.tenant, parent_agent_id=None, depth=0, name="a1",
            role="research", kind=dm.AgentKind.BOT,
            task_spec=dm.TaskEnvelope(
                name="a1", objective="goal-a1", output_schema={},
                boundaries="", parent_goal=run.goal,
            ),
            spawn_round=0, status=dm.AgentStatus.RUNNING, attempts=0,
            idempotency_key=dm.IdempotencyKey(uuid.uuid4().hex), output={},
        )
        env.agent_repo.create(agent)
        for index in (1, 2, 3):
            assert env.attempt_repo.record_agent_attempt_intent(
                run.run_id, run.tenant, agent.agent_id, epoch, index,
                dm.AgentKind.BOT.value, f"agent_swarm_spent{index}", "a1",
            )

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, epoch, worker_id=WORKER,
        ))

        # No fourth persona: the bound item failed before provisioning, the
        # blocking wait saw a dead agent, and the run terminalized instead of
        # being rescheduled for another slice.
        assert factory.creates == {}
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert [a.agent_id for a in agents] == [agent.agent_id]
        assert agents[0].status is dm.AgentStatus.FAILED
        assert agents[0].error == "attempts_exhausted"
        assert outcome == "fail"
        stored = env.run_repo.get(run.run_id, TENANT)
        assert stored.status is dm.RunStatus.FAILED
        assert stored.termination_reason is dm.TerminationReason.ERROR

    def test_resumed_agent_with_budget_left_mints_exactly_one(self, db):
        # The counter-check: a resumed agent one persona short of the cap is
        # still revived, once, under the next ledger ordinal.
        script = [
            _spawn_decision("a1", "goal-a1"),
            _wait_decision("a1"),
            _finish_decision("done"),
        ]
        factory = FakeFactory(scripts={"a1": [{"did": "a1"}]})
        env = _build_env(db, script, factory, config=_config(agent_max_attempts=3),
                         ledger_runtime=True)
        run = _with_policy(_mk_run(), "fail_run")
        claim = _enqueue_and_claim(env, run)
        epoch = claim["claim_epoch"]
        agent = dm.Agent(
            agent_id=dm.AgentId(uuid.uuid4().hex), run_id=run.run_id,
            tenant=run.tenant, parent_agent_id=None, depth=0, name="a1",
            role="research", kind=dm.AgentKind.BOT,
            task_spec=dm.TaskEnvelope(
                name="a1", objective="goal-a1", output_schema={},
                boundaries="", parent_goal=run.goal,
            ),
            spawn_round=0, status=dm.AgentStatus.RUNNING, attempts=0,
            idempotency_key=dm.IdempotencyKey(uuid.uuid4().hex), output={},
        )
        env.agent_repo.create(agent)
        for index in (1, 2):
            assert env.attempt_repo.record_agent_attempt_intent(
                run.run_id, run.tenant, agent.agent_id, epoch, index,
                dm.AgentKind.BOT.value, f"agent_swarm_spent{index}", "a1",
            )

        outcome = asyncio.run(env.handler.handle_slice(
            run.run_id, TENANT, epoch, worker_id=WORKER,
        ))

        assert outcome == "complete"
        assert factory.creates == {"a1": 1}
        agents = env.agent_repo.list_by_run(run.run_id, TENANT)
        assert agents[0].status is dm.AgentStatus.COMPLETED
