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

    worker = NS(tasks={}, _execute=detach, max_duration_s=BOT_EVALUATION_SECONDS)
    for journal in (state.journal, state.second):
        await bot_evaluation.MountedBotEvaluation.launch(
            worker, row, journal, state.store
        )
        await asyncio.gather(*list(worker.tasks.values()))
        clock.now += 900
        row = journal.get("bot", state.rid)
    assert deadlines == [1000 + expected] * 2
