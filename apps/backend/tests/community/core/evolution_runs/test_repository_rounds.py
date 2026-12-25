"""Stop conditions and transactional scheduling for verified repository rounds."""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.evolution_runs.control.rounds import stop_reason
from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
from agentclaw.community.core.evolution_runs.protocols import RunConflict, key
from agentclaw.community.core.repository.implementations.evolution_runs import (
    SqlRunJournal,
)


@pytest.mark.parametrize(
    "verdict,reason",
    [
        ("FAIL", None),
        ("BLOCKED", "gate_blocked"),
        ("PASS", "gate_pass"),
        ("NEEDS_PAIRED_CONFIRMATION", "gate_needs_paired_confirmation"),
    ],
)
def test_only_a_settled_failure_can_continue(verdict, reason):
    payload = dict(
        round_index=1,
        spec={"max_rounds": 3},
        gate={"verdict": verdict},
        final_cases=[{"candidate": False}],
    )
    assert stop_reason(payload) == reason


def test_parent_and_child_commit_together():
    engine = create_engine("sqlite://")
    EvolutionRunModel.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    journal = SqlRunJournal(
        SimpleNamespace(orm_session=sessions, transactional_orm_session=sessions.begin)
    )
    rid = journal.submit("example", "first", "a", {}, 60)
    row = journal.claim("example")
    assert row["id"] == rid
    # Force a duplicate submission after the parent update and verify rollback.
    journal.submit("example", key("rsi-round", rid), "b", {}, 60)
    with pytest.raises(IntegrityError):
        journal.complete_and_enqueue(row, {"round_index": 1}, {"round_index": 2}, 60)
    assert journal.get("example", rid) == row
    journal.move(row, "cancelled", {})
    with pytest.raises(RunConflict):
        journal.complete_and_enqueue(row, {}, {}, 60)
    assert journal.page("example", 1, 20)[0] == 2
    engine.dispose()


def test_legacy_journal_preserves_completed_round_without_unsafe_enqueue():
    from agentclaw.community.core.evolution_runs.control.rounds import finish_round
    from agentclaw.community.core.evolution_runs.protocols import RunJournal

    class Legacy(RunJournal):
        def move(self, row, state, payload):
            return row | {"state": state, "payload": payload}

    payload = dict(
        feedback={"evaluation_id": "first", "sha256": "a" * 64},
        round_index=1,
        scores=[{"candidate": False}],
        spec={
            "max_rounds": 3,
            "api": {"request": {}},
            "max_wall_clock_s": 60,
            "eval_timeout_s": 60,
        },
        operator="owner",
        loop_key="loop",
    )
    result = finish_round(Legacy(), {"id": "first"}, payload)
    assert result["state"] == "completed"
    assert result["payload"] == payload | {"loop_status": "stopped:journal_unavailable"}


@pytest.mark.parametrize("bot", [True, False])
def test_cancel_arriving_at_settlement_prevents_successor(bot):
    from unittest.mock import Mock
    from agentclaw.community.core.evolution_runs.control.rounds import finish_round

    journal = SimpleNamespace(move=Mock(), complete_and_enqueue=Mock())
    payload = dict(
        feedback={"evaluation_id": "first", "sha256": "a" * 64},
        round_index=1,
        gate={"verdict": "FAIL"},
        final_cases=[{"candidate": False}],
        spec={
            "max_rounds": 3,
            "api": {"request": {}},
            "max_wall_clock_s": 60,
            "eval_timeout_s": 60,
        },
        operator="owner",
        loop_key="loop",
    )
    if bot:
        payload["spec"]["bot_experience"] = {"bot_id": "demo"}
        payload["bot_eval_pair"] = {"candidate": {"cases": [{"passed": False}]}}
    row = {"id": "first"}
    store = SimpleNamespace(
        read_bytes={"rsi/runs/first/cancel.json": b'{"cancelled":true}'}.get
    )
    finish_round(journal, row, payload, store=store)
    journal.complete_and_enqueue.assert_not_called()
    assert journal.move.call_args.args[1] == "cancelled"
    assert journal.move.call_args.args[2]["phase"] == "cancelled"
