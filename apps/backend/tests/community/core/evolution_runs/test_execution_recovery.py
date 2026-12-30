"""Durable progress is scoped to a frozen run and a single lease generation."""

import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.evolution_runs import recovery
from agentclaw.community.core.evolution_runs.eval_runtime_protocol import (
    CaseRolloutOutcome,
)
from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
from agentclaw.community.core.evolution_runs.protocols import RunConflict
from agentclaw.community.core.repository.implementations.evolution_runs import (
    SqlRunJournal,
)


@pytest.fixture
def state(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "worker.db"))
    EvolutionRunModel.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    db = NS(orm_session=sessions, transactional_orm_session=sessions.begin)
    journal = SqlRunJournal(db)
    data = dict(
        spec={"conditions_sha256": "fixed"},
        candidate={"patch_sha256": "patch"},
        parent_revision="parent",
        candidate_revision="candidate",
        phase="eval_queued",
    )
    rid = journal.submit("bot", "sub", "fp", data, 600)
    blobs = {}
    store = NS(read_bytes=blobs.get, write_bytes=blobs.__setitem__)
    yield NS(
        journal=journal,
        second=SqlRunJournal(db),
        row=journal.claim("bot"),
        rid=rid,
        store=store,
        blobs=blobs,
    )
    engine.dispose()


@pytest.mark.asyncio
async def test_heartbeat_reclaim_and_fence(state, monkeypatch):
    clock = NS(now=1000)
    monkeypatch.setattr(recovery, "time", NS(time=lambda: clock.now))
    monkeypatch.setattr(recovery, "HEARTBEAT_SECONDS", 0.01)
    first = await recovery.RunLease.claim(state.journal, state.row, "evaluation")
    async with first.heartbeat():
        clock.now += 60
        async with asyncio.timeout(2):
            while first.row["payload"]["execution_lease"]["heartbeat"] != clock.now:
                await asyncio.sleep(0.01)
        clock.now += 31
        assert (
            await recovery.RunLease.claim(state.second, first.row, "evaluation") is None
        )
    clock.now += 60
    new = await recovery.RunLease.claim(state.second, first.row, "evaluation")
    assert new.row["payload"]["execution_lease"]["epoch"] == 2
    with pytest.raises(RunConflict):
        await first.update(phase="failed")
    await new.check()


@pytest.mark.asyncio
async def test_checkpoint_replay_pins_transcript_grade_and_identity(state):
    first = await recovery.RunLease.claim(state.journal, state.row, "evaluation")
    cp = recovery.EvalCheckpoint(first, state.store)
    binding = NS(
        grades={"q1": {"score": 8}},
        transcripts={},
        exchange=AsyncMock(return_value=("sid", "private reply")),
    )
    arm = recovery.ArmCheckpoint(cp, "p", binding)
    case = NS(case_id="q1")
    assert await arm.begin(0, case, "parent") is None
    args = dict(sandbox_id="device", session_id=None, prompt="question", seed=0)
    assert await arm.exchange(binding, **args) == ("sid", "private reply")
    await first.relinquish()

    second = await recovery.RunLease.claim(
        state.second, state.second.get("bot", state.rid), "evaluation"
    )
    new = recovery.ArmCheckpoint(
        recovery.EvalCheckpoint(second, state.store), "p", binding
    )
    assert await new.begin(0, case, "parent") is None
    with pytest.raises(recovery.CheckpointError):
        await new.exchange(binding, **(args | {"sandbox_id": "another"}))
    assert await new.exchange(binding, **args) == ("sid", "private reply")
    binding.exchange.assert_awaited_once()
    outcome = CaseRolloutOutcome(
        "q1",
        "parent",
        "sid",
        ({"role": "assistant", "content": "private reply"},),
        True,
        0.8,
    )
    await new.finish(outcome)
    assert "private reply" not in json.dumps(second.row)
    binding.grades.clear()
    assert await new.begin(0, case, "parent") == outcome
    assert binding.grades["q1"]["score"] == 8
    with pytest.raises(recovery.CheckpointError):
        await new.begin(0, case, "candidate")
    other = recovery.ArmCheckpoint(new.checkpoint, "c", binding)
    assert await other.begin(0, case, "candidate") is None
    sha = second.row["payload"]["eval_checkpoints"]["p/0"]
    state.blobs[cp.root + sha] = b"{}"
    with pytest.raises(recovery.CheckpointError):
        await new.begin(0, case, "parent")


@pytest.mark.asyncio
async def test_live_heartbeat_extends_original_strategy_owner(state, monkeypatch):
    from agentclaw.community.core.evolution_runs.control import strategy_runtime

    clock = NS(now=1000)
    for target in (recovery, strategy_runtime):
        monkeypatch.setattr(target, "time", NS(time=lambda: clock.now))
    lease = await recovery.RunLease.claim(state.journal, state.row, "strategy/0")
    started = lease.row
    clock.now += 60
    await lease.update()
    clock.now += 35
    assert strategy_runtime._owns(started, state.second.get("bot", state.rid))
    clock.now += 60
    assert not strategy_runtime._owns(lease.row, lease.row)
    assert strategy_runtime._owns(lease.row, lease.row, polling=True)


def test_restart_finds_active_run_beyond_display_window(state):
    from unittest.mock import Mock

    from agentclaw.community.core.evolution_runs.mount_loop import MountRunLoopService
    from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel as Run

    row = state.journal.move(
        state.row, "running", state.row["payload"] | {"io_mode": "mount_v1"}
    )
    with state.journal.db.transactional_orm_session() as s:
        s.query(Run).filter_by(id=row["id"]).update({Run.created: 1})
    for index in range(21):
        state.journal.submit("bot", str(index), "fp", row["payload"], 600)
    _, recent = state.second.page("bot", 1, 20)
    assert row["id"] not in {r["id"] for r in recent}
    loop = MountRunLoopService(state.second)
    loop._advance_running = Mock(side_effect=lambda active, **kwargs: active)
    assert loop.step_scope("bot", driver=Mock())["id"] == row["id"]
    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver

    row = state.second.move(
        row, "running", row["payload"] | {"spec": {"api": {"mode": "strategy_only"}}}
    )
    state.blobs[f"rsi/runs/{row['id']}/cancel.json"] = b"cancel"
    driver = ApiMountDriver(
        journal=state.second, store=state.store, coordinator=Mock(), sandbox=Mock()
    )
    assert driver.cancel_pending("bot")["state"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("caller_limit,expected", [(3600, 3590), (86400, 16200)])
async def test_restart_keeps_first_evaluation_deadline(
    state, monkeypatch, caller_limit, expected
):
    from agentclaw.community.core.evolution_runs.control import bot_evaluation
    from agentclaw.community.core.evolution_runs.control.policy import (
        BOT_EVALUATION_SECONDS,
    )

    clock = NS(now=1000)
    monkeypatch.setattr(bot_evaluation, "time", NS(time=lambda: clock.now))
    row = state.journal.move(
        state.row,
        "running",
        state.row["payload"]
        | {"mount_state": {"eval_deadline_ts": clock.now + caller_limit}},
    )
    deadlines = []

    async def detach(lease, journal, store):
        deadlines.append(lease.row["payload"]["eval_execution_until"])
        await lease.relinquish()

    worker = NS(
        tasks={},
        _active_leases={},
        _execute=detach,
        max_duration_s=BOT_EVALUATION_SECONDS,
    )
    for journal in (state.journal, state.second):
        await bot_evaluation.MountedBotEvaluation.launch(
            worker, row, journal, state.store
        )
        await asyncio.gather(*list(worker.tasks.values()))
        clock.now += 900
        row = journal.get("bot", state.rid)
    assert deadlines == [1000 + expected] * 2


def test_launch_ack_reused_and_unconfirmed_intent_never_reissued(state, monkeypatch):
    from unittest.mock import Mock

    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
    from agentclaw.community.core.evolution_runs.mount_driver import (
        MountRunDriver,
        MountRunState,
    )

    root = "rsi/runs/" + state.rid
    spec = NS(run_id=state.rid, scope="bot", run_oss_prefix=lambda: root, baseline=None)
    api = dict(environment="test", tenant="test", owner="owner", manifest=[])
    state.journal.move(
        state.row, "running", dict(spec={"api": api}, recover_start=True)
    )
    state.store.create_once = state.blobs.setdefault
    launched = MountRunState(
        state.rid,
        "strategy_running",
        1234,
        sandbox_id="sandbox",
        ownership={"rsi_run": state.rid},
    )
    start = Mock(return_value=launched)
    monkeypatch.setattr(MountRunDriver, "start_strategy", start)
    for journal in (state.journal, state.second):
        driver = ApiMountDriver(
            journal=journal, coordinator=Mock(), store=state.store, sandbox=Mock()
        )
        assert driver.start_strategy(spec) == launched
    del state.blobs[root + "/host/strategy-start.json"]
    assert driver.start_strategy(spec).phase == "pending"
    start.assert_called_once()


@pytest.mark.asyncio
async def test_failed_heartbeat_stops_worker_without_publishing(state, monkeypatch):
    monkeypatch.setattr(recovery, "HEARTBEAT_SECONDS", 0.01)
    lease = await recovery.RunLease.claim(state.journal, state.row, "evaluation")
    state.second.move(lease.row, "cancelled", lease.row["payload"])

    async def work():
        async with lease.heartbeat():
            await asyncio.Event().wait()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.create_task(work()), timeout=3)
    await lease.relinquish()
    assert state.journal.get("bot", state.rid)["state"] == "cancelled"


@pytest.mark.asyncio
async def test_checkpoint_io_failure_preserves_last_pointer(state):
    from unittest.mock import Mock

    lease = await recovery.RunLease.claim(state.journal, state.row, "evaluation")
    cp = recovery.EvalCheckpoint(lease, state.store)
    await cp.save("p/0", {"score": 1})
    previous = lease.row["payload"]["eval_checkpoints"]
    state.store.read_bytes = Mock(side_effect=OSError("unavailable"))
    with pytest.raises(recovery.CheckpointError):
        await cp.save("p/0", {"score": 2})
    with pytest.raises(recovery.CheckpointError):
        await cp.load("p/0")
    assert state.second.get("bot", state.rid)["payload"]["eval_checkpoints"] == previous


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [False, True])
async def test_replacement_sandbox_never_inherits_a_live_session(state, complete):
    cp = recovery.EvalCheckpoint(
        await recovery.RunLease.claim(state.journal, state.row, "evaluation"),
        state.store,
    )
    case = NS(case_id="one", turns=["first", "second"])
    binding = NS(exchange=AsyncMock(side_effect=[("old", "a"), ("old", "b")]))
    earlier = recovery.ArmCheckpoint(cp, "c", binding)
    await earlier.begin(0, case, "candidate", sandbox_id="A")
    await earlier.exchange(
        binding, sandbox_id="A", session_id=None, prompt="first", seed=4
    )
    if complete:
        await earlier.exchange(
            binding, sandbox_id="A", session_id="old", prompt="second", seed=4
        )
    replacement = NS(exchange=AsyncMock(return_value=("new", "fresh")))
    arm = recovery.ArmCheckpoint(cp, "c", replacement)
    await arm.begin(0, case, "candidate", sandbox_id="B")
    first = await arm.exchange(
        replacement, sandbox_id="B", session_id=None, prompt="first", seed=4
    )
    if complete:
        assert first == ("old", "a")
        assert await arm.exchange(
            replacement, sandbox_id="B", session_id="old", prompt="second", seed=4
        ) == ("old", "b")
        replacement.exchange.assert_not_awaited()
    else:
        assert first == ("new", "fresh")
        assert replacement.exchange.await_args.kwargs["session_id"] is None
        again = recovery.ArmCheckpoint(cp, "c", replacement)
        await again.begin(0, case, "candidate", sandbox_id="B")
        assert (
            await again.exchange(
                replacement, sandbox_id="B", session_id=None, prompt="first", seed=4
            )
            == first
        )
        replacement.exchange.assert_awaited_once()


def test_plain_store_cannot_repeat_pending_launch(state):
    from unittest.mock import Mock
    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
    from agentclaw.community.core.evolution_runs.mount_loop import MountRunLoopService

    state.journal.move(
        state.row,
        "running",
        dict(
            io_mode="mount_v1",
            phase="pending",
            recover_start=True,
            spec={"api": {"mode": "strategy_only"}},
        ),
    )
    driver = ApiMountDriver(
        journal=state.second, coordinator=Mock(), store=state.store, sandbox=Mock()
    )
    driver.start_strategy = Mock()
    result = MountRunLoopService(state.second).step_scope("bot", driver=driver)
    driver.start_strategy.assert_not_called()
    assert (
        result["state"] == "failed"
        and result["payload"]["error"] == "unconfirmed_launch"
    )


def test_fork_resume_keeps_first_notification_and_deadline(state):
    from unittest.mock import Mock
    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
    from agentclaw.community.core.evolution_runs.mount_driver import MountRunState

    state.journal.move(
        state.row,
        "running",
        dict(recover_start=True, spec={"api": {"parent_run_id": "previous"}}),
    )
    state.store.create_once = state.blobs.setdefault
    spec = NS(
        scope="bot",
        run_id=state.rid,
        run_oss_prefix=lambda: "rsi/runs/" + state.rid,
        paired_bot_eval=False,
    )
    launch = Mock(
        side_effect=lambda spec, p, now: MountRunState(
            spec.run_id,
            "eval_queued",
            now + 600,
            eval_deadline_ts=now + 600,
            request_sha256="original",
        )
    )
    for journal, ts in [(state.journal, 10), (state.second, 110)]:
        driver = ApiMountDriver(
            journal=journal, coordinator=Mock(), store=state.store, sandbox=Mock()
        )
        driver._fork = launch
        result = driver.start_strategy(spec, now=ts)
        assert result.eval_deadline_ts == 610 and result.request_sha256 == "original"
    launch.assert_called_once()


@pytest.mark.asyncio
async def test_model_shutdown_drains_response_before_cancelling():
    from agentclaw.community.core.evolution_runs.control.model_relay import ModelRelay

    relay = ModelRelay(None, None)
    done = []

    async def respond():
        await asyncio.sleep(0)
        done.append("persisted")

    relay.tasks["run"] = asyncio.create_task(respond())
    await relay.shutdown()
    assert done == ["persisted"]


def test_reconcile_sealed_evaluation_only_repairs_missing_marker(state, monkeypatch):
    from unittest.mock import Mock
    from agentclaw.community.core.evolution_runs import mount_loop
    from agentclaw.community.core.evolution_runs.mount_driver import MountRunState

    root = "rsi/runs/" + state.rid
    spec = NS(run_oss_prefix=lambda: root)
    monkeypatch.setattr(mount_loop, "_spec_from_payload", lambda *args: spec)
    frozen = MountRunState(state.rid, "eval_queued", 500, eval_deadline_ts=500)
    completion = {"status": "completed", "run_id": state.rid}
    row = state.journal.move(
        state.row,
        "running",
        state.row["payload"]
        | {
            "io_mode": "mount_v1",
            "eval_completion": completion,
            "mount_state": frozen.to_dict(),
        },
    )
    driver = Mock()
    driver.poll_evaluation.return_value = (frozen, None)
    loop = mount_loop.MountRunLoopService(state.second)
    marker = root + "/eval/output/result.json"
    assert (
        loop.step_scope("bot", driver=driver, store=state.store, now=100)["fence"]
        == row["fence"]
    )
    assert json.loads(state.blobs[marker]) == completion
    state.blobs[marker] = b"mismatch"
    loop.step_scope("bot", driver=driver, store=state.store, now=101)
    assert state.blobs[marker] == b"mismatch"
    driver.start_strategy.assert_not_called()


@pytest.mark.asyncio
async def test_bot_compensation_restart_preserves_budgets_and_low_grade(state):
    from agentclaw.community.core.evolution_runs.control.bot_judge import (
        ConversationJudge,
    )

    options = {
        "judge_max_retries": 2,
        "case_max_retries": 1,
        "empty_answer_max_retries": 1,
    }
    binding = NS(grades={}, transcripts={}, evaluation_options=options)
    case = NS(case_id="q", turns=("hello",), metadata={})

    async def claim(journal):
        lease = await recovery.RunLease.claim(
            journal, journal.get("bot", state.rid), "evaluation"
        )
        arm = recovery.ArmCheckpoint(
            recovery.EvalCheckpoint(lease, state.store), "c", binding
        )
        assert await arm.begin(0, case, "candidate", sandbox_id="device") is None
        return arm

    old = await claim(state.journal)
    assert not await old.retry_inference("uncertain", "device")
    assert await old.retry_inference("empty_evaluation_answer", "device")
    prefix = old.key
    await old.checkpoint.lease.relinquish()
    arm = await claim(state.second)
    assert prefix == arm.key
    assert not await arm.retry_inference("empty_evaluation_answer", "device")
    assert await arm.retry_inference("inference_timeout", "device")
    assert arm.key != prefix
    assert not await arm.retry_inference("inference_timeout", "device")
    complete = AsyncMock(
        side_effect=[
            TimeoutError(),
            asyncio.CancelledError(),
            '{"score":2,"reason":"incomplete"}',
        ]
    )
    judge = ConversationJudge({"model": "test", "rubric": "quality"}, complete)
    with pytest.raises(asyncio.CancelledError):
        await judge.grade(case, [{}, {}], options=options, recovery=arm)
    await arm.checkpoint.lease.relinquish()
    current = await claim(state.journal)
    for _ in range(2):
        grade = await judge.grade(case, [{}, {}], options=options, recovery=current)
        assert grade["score"] == 2 and grade["attempts"] == 3
    assert complete.await_count == 3
