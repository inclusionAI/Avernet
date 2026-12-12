"""Backlog regression: real SQLite, fake ports, no external messages."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from engine.community.core.dws_hosting.connection import DwsIntake
from engine.community.core.dws_hosting.execution import invocation_for
from engine.community.kernel.dws_connection import (
    HistoryResult,
    IntakePolicy,
    ListenerNotice,
)
from engine.community.kernel.dws_execution import HostingScope
from engine.community.kernel.dws_runtime import RuntimePolicy
from engine.community.plugins.dws_hosting.database import HostingDatabase
from engine.community.plugins.dws_hosting.state import SqliteHostingStateStore

from .test_context import permitted_context
from .test_delivery import resolve
from .test_intake import Connection, wait_until
from .test_runtime import runtime_case, stop
from .test_state_contract import identity, message


def bounded_case(tmp_path):
    case = list(runtime_case(tmp_path))
    case[1] = SqliteHostingStateStore(
        case[4], runtime_policy=RuntimePolicy(max_pending=1)
    )
    case[0].state = case[1]
    case[0].executor.state = case[1]
    return case


def query(directory, sql, params=()):
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        return db.execute(sql, params).fetchall()


def test_terminal_manual_records_do_not_starve_real_pending_work(tmp_path):
    runtime, state, ledger, first, directory, _, _, _, _ = runtime_case(tmp_path)
    turn = first
    for i in range(25):
        ledger.reserve(turn, invocation_for(turn))
        ledger.require_manual(
            "binding", turn.turn_id, "identity_unavailable", ended=True
        )
        assert runtime.outbox.enqueue("binding", turn.turn_id, now_ms=10000) is None
        now = 10000 + i * 5000
        state.ingest("binding", message(str(i), created=now), now_ms=now)
        turn = state.claim_ready("binding", now_ms=now + 4000)
    resolve(ledger, turn)
    state.ingest("binding", message("unreserved", chat="other"), now_ms=200000)
    unreserved = state.claim_ready("binding", now_ms=204000)
    pending = runtime.operations.pending(identity(), limit=20)
    assert [(p.turn_id, p.has_execution) for p in pending] == [
        (turn.turn_id, True),
        (unreserved.turn_id, False),
    ]
    # Repeated scheduling never picks the old manual rows; retain their evidence.
    assert runtime.operations.pending(identity(), limit=20) == pending
    assert query(directory, "SELECT count(*) FROM executions WHERE state='manual'") == [
        (25,)
    ]


def test_pending_keeps_completed_in_scope_notice_gap_but_not_cancelled(tmp_path):
    runtime, state, ledger, turn, directory, _, _, _, clock = runtime_case(tmp_path)
    ledger.reserve(turn, invocation_for(turn, permitted_context(turn)))
    ledger.record_scope(
        "binding",
        turn.turn_id,
        HostingScope(decision="allow", reason_code="inside_rule"),
    )
    ledger.require_manual(
        "binding", turn.turn_id, "reply_review_unavailable", ended=True
    )
    assert [p.turn_id for p in runtime.operations.pending(identity(), limit=20)] == [
        turn.turn_id
    ]
    assert runtime.outbox.enqueue("binding", turn.turn_id, now_ms=clock()) is not None
    assert runtime.operations.pending(identity(), limit=20) == ()
    # A revoked result without an outbox is not runnable recovery work either.
    state.ingest("binding", message("next", chat="other"), now_ms=11000)
    other = state.claim_ready("binding", now_ms=15000)
    resolve(ledger, other)
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute(
            "UPDATE batches SET state='cancelled' WHERE batch_id=?", (other.turn_id,)
        )
    assert runtime.operations.pending(identity(), limit=20) == ()


def test_full_queue_stages_deduplicated_input_and_keeps_original_deadline(tmp_path):
    runtime, state, _, first, directory, _, _, _, _ = bounded_case(tmp_path)
    for mid, now in [("a", 7000), ("b", 8000), ("c", 13000)]:
        assert state.ingest("binding", message(mid), now_ms=now) == "queued"
    assert (
        state.ingest("binding", message("a", text="changed"), now_ms=90000)
        == "duplicate"
    )
    assert (
        state.ingest("binding", message("owner", sender="self"), now_ms=14000)
        == "ignored"
    )
    assert query(directory, "SELECT count(*) FROM batches") == [(1,)]
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(3,)]
    # Reopen the store: pending input survives, but no old turn is replayed.
    state = SqliteHostingStateStore(
        directory, runtime_policy=RuntimePolicy(max_pending=1)
    )
    assert state.claim_ready("binding", now_ms=20000) is None
    state.finish_turn("binding", first.turn_id, "completed")
    state.confirm_rule("binding", "Updated rule")
    second = state.claim_ready("binding", now_ms=20000)
    assert [m.message_id for m in second.messages] == ["a", "b"]
    assert second.rule_text == "Updated rule"
    assert query(
        directory,
        "SELECT first_ms,deadline_ms FROM batches WHERE batch_id=?",
        (second.turn_id,),
    ) == [(7000, 12000)]
    assert runtime.operations.status(identity()).pending_batches == 1
    state.finish_turn("binding", second.turn_id, "completed")
    third = state.claim_ready("binding", now_ms=20000)
    assert [m.message_id for m in third.messages] == ["c"]
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]


def test_existing_batch_can_fill_without_consuming_another_slot(tmp_path):
    _, state, _, first, directory, _, _, _, _ = bounded_case(tmp_path)
    state.finish_turn("binding", first.turn_id, "completed")
    state.ingest("binding", message("a"), now_ms=10000)
    state.ingest("binding", message("b"), now_ms=11000)
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]
    turn = state.claim_ready("binding", now_ms=15000)
    assert [m.message_id for m in turn.messages] == ["a", "b"]


@pytest.mark.parametrize("control", ["disable", "takeover"])
def test_revocation_never_revives_deferred_messages(tmp_path, control):
    runtime, state, _, first, directory, _, _, _, _ = bounded_case(tmp_path)
    state.ingest("binding", message("waiting"), now_ms=7000)
    if control == "disable":
        state.set_enabled("binding", False, now_ms=8000)
        state.set_enabled("binding", True, now_ms=9000)
    else:
        state.set_takeover("binding", "chat", True, now_ms=8000)
        state.set_takeover("binding", "chat", False, now_ms=9000)
    runtime.operations.maintain(identity(), now_ms=10000)
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]
    assert state.claim_ready("binding", now_ms=15000) is None
    assert state.ingest("binding", message("waiting"), now_ms=15000) == "duplicate"


def test_expired_deferral_allows_retention_but_preserves_unknown_evidence(tmp_path):
    runtime, state, ledger, first, directory, _, _, _, _ = bounded_case(tmp_path)
    ledger.reserve(first, invocation_for(first))
    ledger.mark_unknown("binding", first.turn_id, "uncertain")
    state.ingest("binding", message("waiting"), now_ms=7000)
    runtime.operations.maintain(identity(), now_ms=40 * 86400000)
    assert query(
        directory, "SELECT message_json != '' FROM inbox WHERE message_id='waiting'"
    ) == [(0,)]
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]
    assert state.ingest("binding", message("waiting"), now_ms=40 * 86400000) == "duplicate"
    assert ledger.get("binding", first.turn_id).state == "unknown"
    assert state.claim_ready("binding", now_ms=40 * 86400000) is None


def test_parallel_intake_does_not_exceed_batch_limit(tmp_path):
    runtime, state, _, first, directory, _, _, _, _ = bounded_case(tmp_path)
    state.finish_turn("binding", first.turn_id, "completed")

    def ingest(i):
        return state.ingest("binding", message(str(i), chat=f"chat-{i}"), now_ms=10000)

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(ingest, range(10))) == ["queued"] * 10
    assert runtime.operations.status(identity()).pending_batches == 1
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(9,)]


@pytest.mark.parametrize(
    "phase", ["unreserved", "resolved", "unknown_execution", "unknown_delivery"]
)
async def test_full_queue_restart_reconciles_before_draining_and_keeps_listener(
    tmp_path, phase
):
    runtime, state, ledger, first, directory, sender, engine, _, clock = bounded_case(
        tmp_path
    )
    if phase in ("resolved", "unknown_delivery"):
        resolve(ledger, first)
    if phase == "unknown_execution":
        ledger.reserve(first, invocation_for(first))
        ledger.mark_unknown("binding", first.turn_id, "uncertain")
    if phase == "unknown_delivery":
        runtime.outbox.enqueue("binding", first.turn_id, now_ms=clock())
        claim = runtime.outbox.claim("binding", now_ms=clock())
        assert runtime.outbox.start_send(claim, now_ms=clock()) is not None
    client = Connection()
    client.result = HistoryResult(
        messages=(message("deferred"),), observed_ids=("deferred",)
    )
    runtime.recovery.record_hint(
        "binding",
        ListenerNotice(
            kind="conversation",
            conversation_id="chat",
            message_id="deferred",
            created_at_ms=2000,
        ),
    )
    runtime.intake = DwsIntake(
        identity(),
        client,
        state,
        runtime.recovery,
        clock_ms=clock,
        policy=IntakePolicy(poll_seconds=0.01),
    )
    runtime.recovery.block_intake("binding")
    assert not runtime.operations.status(identity()).intake_ready
    assert not engine.calls and not sender.sent
    task = asyncio.create_task(runtime.run())
    try:
        if phase.startswith("unknown"):
            await wait_until(lambda: runtime.operations.status(identity()).intake_ready)
            await asyncio.sleep(0.05)
            assert not engine.calls and not sender.sent and not task.done()
            assert runtime.operations.pending(identity(), limit=20) == ()
            assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(1,)]
            assert runtime.operations.status(identity()).pending_batches == 1
            return
        await wait_until(lambda: len(sender.sent) == 1)
        clock.now = 20000
        await wait_until(lambda: len(sender.sent) == 2)
        assert len(engine.calls) == (1 if phase == "resolved" else 2)
        assert client.listener_attempts == 1 and not task.done()
        assert runtime.operations.status(identity()).intake_ready
        assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]
        assert query(directory, "SELECT count(*) FROM intake_hints") == [(0,)]
    finally:
        await stop(task)


def test_failed_defer_is_atomic_and_leaves_message_retryable(tmp_path):
    _, state, _, _, directory, _, _, _, _ = bounded_case(tmp_path)
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute(
            "CREATE TRIGGER reject_defer BEFORE INSERT ON deferred_inbox BEGIN SELECT RAISE(ABORT, 'full'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        state.ingest("binding", message("waiting"), now_ms=7000)
    assert query(
        directory, "SELECT count(*) FROM inbox WHERE message_id='waiting'"
    ) == [(0,)]


def test_failed_admission_keeps_original_deferred_record(tmp_path):
    _, state, _, first, directory, _, _, _, _ = bounded_case(tmp_path)
    state.ingest("binding", message("waiting"), now_ms=7000)
    state.finish_turn("binding", first.turn_id, "completed")
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute(
            "CREATE TRIGGER reject_admit BEFORE DELETE ON deferred_inbox BEGIN SELECT RAISE(ABORT, 'full'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        state.claim_ready("binding", now_ms=12000)
    assert query(
        directory, "SELECT batch_id FROM inbox WHERE message_id='waiting'"
    ) == [(None,)]
    assert query(directory, "SELECT count(*) FROM batches") == [(1,)]
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(1,)]


def test_v7_migration_preserves_controls_and_existing_work(tmp_path):
    runtime, state, _, first, directory, _, _, _, _ = bounded_case(tmp_path)
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        controls = db.execute("SELECT * FROM bindings").fetchall()
        db.execute("DROP TABLE deferred_inbox")
        db.execute("PRAGMA user_version=7")
    HostingDatabase(directory)
    HostingDatabase(directory)
    assert query(directory, "SELECT * FROM bindings") == controls
    assert state.get_turn("binding", first.turn_id) == first
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]
    assert query(directory, "PRAGMA user_version") == [(8,)]
    assert query(directory, "PRAGMA foreign_key_check") == []


def test_v8_migration_failure_does_not_advance_version(tmp_path):
    _, _, _, _, directory, _, _, _, _ = bounded_case(tmp_path)
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        # Existing destination means a corrupt fixture, not a usable v7 database.
        db.execute("PRAGMA user_version=7")
    with pytest.raises(sqlite3.OperationalError):
        HostingDatabase(directory)
    assert query(directory, "PRAGMA user_version") == [(7,)]
