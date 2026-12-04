"""Five-minute source-time limits, using SQLite and offline engine/sender ports."""

import sqlite3

import pytest

from engine.community.core.dws_hosting.delivery import HostingDeliveryWorker
from engine.community.core.dws_hosting.execution import HostingExecutor, invocation_for
from engine.community.kernel.dws_connection import ListenerNotice
from engine.community.kernel.dws_delivery import DeliveryReceipt
from engine.community.kernel.dws_execution import EngineUpdate, HostingScope
from engine.community.kernel.dws_freshness import MESSAGE_MAX_AGE_MS, message_is_fresh
from engine.community.kernel.dws_runtime import RuntimePolicy
from engine.community.plugins.dws_hosting.outbox import SqliteHostingOutbox
from engine.community.plugins.dws_hosting.recovery import SqliteHostingRecoveryStore
from engine.community.plugins.dws_hosting.runtime import SqliteHostingRuntimeStore
from engine.community.plugins.dws_hosting.state import SqliteHostingStateStore

from .test_backlog_recovery import query
from .test_context import permitted_context
from .test_delivery import Clock, Sender, resolve
from .test_execution import Engine, build_execution, result_json
from .test_state_contract import identity, message

EXPIRES = 1001 + MESSAGE_MAX_AGE_MS


def store_at(tmp_path):
    state = SqliteHostingStateStore(tmp_path / "hosting")
    state.bind(identity())
    state.confirm_rule("binding", "Reply to verified contacts.")
    state.set_enabled("binding", True, now_ms=1000)
    return state


@pytest.mark.parametrize(
    "age,eligible", [(299999, True), (300000, False), (300001, False)]
)
def test_intake_uses_original_time_not_receipt_time(tmp_path, age, eligible):
    state = store_at(tmp_path)
    now = 1001 + age
    assert state.ingest("binding", message(), now_ms=now) == (
        "queued" if eligible else "ignored"
    )
    assert (
        state.ingest("binding", message(text="changed"), now_ms=now + 1) == "duplicate"
    )
    assert message_is_fresh(1001, now) is eligible
    assert not message_is_fresh(0, now)
    assert not message_is_fresh(now + 1, now)


def test_mixed_batch_filters_only_old_inputs_before_freezing(tmp_path):
    state = store_at(tmp_path)
    state.ingest("binding", message("old"), now_ms=298000)
    state.ingest("binding", message("new", created=298001), now_ms=298001)
    turn = state.claim_ready("binding", now_ms=302001)
    assert [m.message_id for m in turn.messages] == ["new"]
    assert len(query(tmp_path / "hosting", "SELECT * FROM inbox")) == 2


def test_expired_collecting_and_deferred_rows_do_not_block_fresh_work(tmp_path):
    state = store_at(tmp_path)
    directory = tmp_path / "hosting"
    state = SqliteHostingStateStore(
        directory, runtime_policy=RuntimePolicy(max_pending=1)
    )
    state.ingest("binding", message("first"), now_ms=2000)
    state.ingest("binding", message("deferred", chat="other"), now_ms=10000)
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(1,)]
    operations = SqliteHostingRuntimeStore(directory)
    operations.prepare_restart(identity(), now_ms=EXPIRES)
    assert query(directory, "SELECT count(*) FROM deferred_inbox") == [(0,)]
    assert query(directory, "SELECT state FROM batches") == [("cancelled",)]
    assert (
        state.ingest("binding", message("new", created=EXPIRES), now_ms=EXPIRES)
        == "queued"
    )
    assert (
        state.claim_ready("binding", now_ms=EXPIRES + 4000).messages[0].message_id
        == "new"
    )
    assert state.ingest("binding", message("first"), now_ms=EXPIRES) == "duplicate"


@pytest.mark.parametrize(
    "stage",
    [
        "unreserved",
        "received",
        "resolved",
        "manual",
        "queued",
        "claimed",
        "manual-queued",
        "manual-claimed",
    ],
)
def test_upgrade_expires_old_backlog_without_sending_or_resetting_controls(
    tmp_path, stage
):
    state, ledger, turn, directory = build_execution(tmp_path)
    outbox = SqliteHostingOutbox(directory)
    if stage != "unreserved":
        if stage == "received":
            request = invocation_for(turn, permitted_context(turn))
            ledger.reserve(turn, request)
            ledger.record_update(
                "binding",
                turn.turn_id,
                EngineUpdate(
                    run_id=request.run_id,
                    status="completed",
                    result_json=result_json(),
                ),
            )
        elif stage.startswith("manual"):
            ledger.reserve(turn, invocation_for(turn, permitted_context(turn)))
            ledger.record_scope(
                "binding",
                turn.turn_id,
                HostingScope(decision="allow", reason_code="inside_rule"),
            )
            ledger.require_manual(
                "binding", turn.turn_id, "reply_review_unavailable", ended=True
            )
        else:
            resolve(ledger, turn)
        if stage in ("queued", "claimed", "manual-queued", "manual-claimed"):
            outbox.enqueue("binding", turn.turn_id, now_ms=10000)
        if stage in ("claimed", "manual-claimed"):
            outbox.claim("binding", now_ms=10000)
    before = query(
        directory, "SELECT enabled, epoch, rule_version, rule_text FROM bindings"
    )
    # Existing v7 databases have no expiry columns or deferred table.
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute("DROP TABLE deferred_inbox")
        db.execute("PRAGMA user_version = 7")
    runtime = SqliteHostingRuntimeStore(directory)
    runtime.prepare_restart(identity(), now_ms=EXPIRES)
    runtime.maintain(identity(), now_ms=EXPIRES)
    assert query(directory, "SELECT state FROM batches") == [("cancelled",)]
    assert runtime.pending(identity(), limit=20) == ()
    assert state.get_turn("binding", turn.turn_id) == turn
    assert (
        query(directory, "SELECT enabled, epoch, rule_version, rule_text FROM bindings")
        == before
    )
    assert query(directory, "SELECT count(*) FROM inbox WHERE message_json != ''") == [
        (1,)
    ]
    if stage != "unreserved":
        record = ledger.get("binding", turn.turn_id)
        assert record.state == "cancelled" and record.reason == "message_expired"
    assert outbox.claim("binding", now_ms=EXPIRES) is None


@pytest.mark.parametrize("action", ["reply", "escalate"])
@pytest.mark.parametrize("stage", ["enqueue", "claim", "preflight"])
async def test_reply_and_owner_notice_cannot_start_after_expiry(
    tmp_path, action, stage
):
    _, ledger, turn, directory = build_execution(tmp_path)
    resolve(ledger, turn, action=action)
    # Identity evidence remains valid so this test isolates message-age expiry.
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute(
            "UPDATE executions SET invocation_json = json_set(invocation_json, '$.hosting_context.expires_ms', ?)",
            (EXPIRES + 10000,),
        )
    outbox, clock, sender = SqliteHostingOutbox(directory), Clock(), Sender()
    if stage == "enqueue":
        assert outbox.enqueue("binding", turn.turn_id, now_ms=EXPIRES) is None
        assert query(directory, "SELECT count(*) FROM outbox") == [(0,)]
        return
    row = outbox.enqueue("binding", turn.turn_id, now_ms=clock())
    if stage == "claim":
        clock.now = EXPIRES
    else:
        clock.now = EXPIRES - 1
        sender.on_preflight = lambda: setattr(clock, "now", EXPIRES)
    worker = HostingDeliveryWorker(outbox, sender, clock)
    await worker.run_once("binding")
    saved = outbox.get("binding", row.delivery.delivery_id)
    assert saved.state == "cancelled" and saved.reason == "message_expired"
    assert sender.sent == []


@pytest.mark.parametrize(
    "stage",
    ["before", "context", "reserve", "scope", "scope-save", "generation", "review"],
)
async def test_executor_checks_deadline_between_slow_phases(
    tmp_path, monkeypatch, stage
):
    state, ledger, turn, directory = build_execution(tmp_path)
    clock = Clock()
    scopes = []
    if stage in ("reserve", "scope-save"):
        method = "reserve" if stage == "reserve" else "record_scope"
        original = getattr(ledger, method)

        def slow_write(*args, **kwargs):
            result = original(*args, **kwargs)
            clock.now = EXPIRES
            return result

        monkeypatch.setattr(ledger, method, slow_write)

    class Context:
        async def prepare(self, current):
            if stage == "context":
                clock.now = EXPIRES
            return permitted_context(current)

    class SlowEngine(Engine):
        async def classify_scope(self, data, prompt):
            scopes.append(data)
            if stage == "scope":
                clock.now = EXPIRES
            return await super().classify_scope(data, prompt)

        async def review_reply(self, request):
            if stage == "review":
                clock.now = EXPIRES
            return await super().review_reply(request)

    engine = SlowEngine()
    if stage == "before":
        clock.now = EXPIRES
    if stage == "generation":
        engine.on_ack = lambda: setattr(clock, "now", EXPIRES)
    worker = HostingExecutor(state, ledger, engine, Context(), clock_ms=clock)
    result = await worker.execute("binding", turn.turn_id)
    assert result is None or result.state == "cancelled"
    assert len(engine.calls) == int(stage in ("generation", "review"))
    assert len(engine.reviews) == int(stage == "review")
    assert len(scopes) == int(stage in ("scope", "scope-save", "generation", "review"))
    assert query(directory, "SELECT count(*) FROM outbox") == [(0,)]


@pytest.mark.parametrize("state_name", ["dispatching", "accepted", "unknown"])
def test_expiry_never_claims_uncertain_engine_work_has_ended(tmp_path, state_name):
    _, ledger, turn, directory = build_execution(tmp_path)
    request = invocation_for(turn)
    ledger.reserve(turn, request)
    if state_name != "dispatching":
        ledger.record_update(
            "binding",
            turn.turn_id,
            EngineUpdate(run_id=request.run_id, status=state_name),
        )
    assert ledger.expire("binding", turn.turn_id, now_ms=EXPIRES)
    assert ledger.get("binding", turn.turn_id).state == state_name
    SqliteHostingRuntimeStore(directory).prepare_restart(identity(), now_ms=EXPIRES)
    assert ledger.get("binding", turn.turn_id).state == "unknown"


@pytest.mark.parametrize("outcome", ["awaiting", "unknown", "sent", "manual"])
async def test_late_receipts_remain_truthful_and_never_resend(tmp_path, outcome):
    _, ledger, turn, directory = build_execution(tmp_path)
    resolve(ledger, turn)
    outbox, clock, sender = SqliteHostingOutbox(directory), Clock(), Sender()
    outbox.enqueue("binding", turn.turn_id, now_ms=clock())
    receipt = {
        "awaiting": DeliveryReceipt(status="accepted", task_id="task"),
        "unknown": DeliveryReceipt(status="unknown"),
        "sent": DeliveryReceipt(
            status="sent", message_id="sent", conversation_id="chat"
        ),
        "manual": DeliveryReceipt(status="rejected"),
    }[outcome]
    sender.receipt = receipt
    worker = HostingDeliveryWorker(outbox, sender, clock)
    first = await worker.run_once("binding")
    clock.now = EXPIRES
    SqliteHostingRuntimeStore(directory).maintain(identity(), now_ms=clock())
    assert ledger.expire("binding", turn.turn_id, now_ms=clock())
    assert outbox.get("binding", first.delivery.delivery_id).state == outcome
    sender.receipt = DeliveryReceipt(
        status="sent", task_id="task", message_id="confirmed", conversation_id="chat"
    )
    result = await worker.run_once("binding")
    assert len(sender.sent) == 1
    if outcome == "awaiting":
        assert result.state == "sent" and len(sender.inspected) == 1
    else:
        assert result is None and sender.inspected == []


def test_recovery_skips_expired_gap_but_still_requires_complete_recent_scan(tmp_path):
    store_at(tmp_path)
    recovery = SqliteHostingRecoveryStore(tmp_path / "hosting")
    recovery.block_intake("binding")
    now = 10 * 86400000 + 123
    for mid, created in [("old", 2000), ("fresh", now - 10000)]:
        recovery.record_hint(
            "binding",
            ListenerNotice(
                kind="conversation",
                conversation_id="chat",
                message_id=mid,
                created_at_ms=created,
            ),
        )
    hints = recovery.pending_hints("binding", now_ms=now)
    assert len(hints) == 1 and hints[0].start_ms > now - MESSAGE_MAX_AGE_MS
    window = recovery.recovery_window(
        "binding", now_ms=now, overlap_ms=30000, window_ms=300000
    )
    assert window.start_ms == (now - MESSAGE_MAX_AGE_MS) // 1000 * 1000
    assert window.end_ms == now // 1000 * 1000
    operations = SqliteHostingRuntimeStore(tmp_path / "hosting")
    assert not operations.status(identity()).intake_ready
    assert recovery.complete_recovery(window)
    assert operations.status(identity()).intake_ready


def test_invalid_snapshot_is_never_sent_and_expiry_failure_is_not_swallowed(tmp_path):
    _, ledger, turn, directory = build_execution(tmp_path)
    resolve(ledger, turn)
    outbox = SqliteHostingOutbox(directory)
    queued = outbox.enqueue("binding", turn.turn_id, now_ms=10000)
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute(
            "UPDATE batches SET snapshot_json = '{}' WHERE batch_id = ?",
            (turn.turn_id,),
        )
        db.execute(
            "CREATE TRIGGER deny_expiry BEFORE UPDATE ON outbox BEGIN SELECT RAISE(ABORT, 'full'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        outbox.claim("binding", now_ms=10000)
    assert outbox.get("binding", queued.delivery.delivery_id).state == "queued"
    with sqlite3.connect(directory / "dws_hosting.sqlite3") as db:
        db.execute("DROP TRIGGER deny_expiry")
    assert outbox.claim("binding", now_ms=10000) is None
    assert (
        outbox.get("binding", queued.delivery.delivery_id).reason == "message_expired"
    )


def test_newer_message_cannot_extend_a_frozen_turn(tmp_path):
    state = store_at(tmp_path)
    state.ingest("binding", message("old"), now_ms=296000)
    state.ingest("binding", message("new", created=296000), now_ms=296000)
    turn = state.claim_ready("binding", now_ms=300000)
    assert len(turn.messages) == 2
    from engine.community.plugins.dws_hosting.executions import (
        SqliteHostingExecutionStore,
    )

    ledger = SqliteHostingExecutionStore(tmp_path / "hosting")
    resolve(ledger, turn)
    assert ledger.expire("binding", turn.turn_id, now_ms=EXPIRES)
    assert ledger.get("binding", turn.turn_id).state == "cancelled"
    assert state.get_turn("binding", turn.turn_id) == turn


async def test_fresh_result_still_sends_with_original_safety_checks(tmp_path):
    _, ledger, turn, directory = build_execution(tmp_path)
    resolve(ledger, turn)
    outbox, clock, sender = SqliteHostingOutbox(directory), Clock(), Sender()
    clock.now = EXPIRES - 2
    outbox.enqueue("binding", turn.turn_id, now_ms=clock())
    result = await HostingDeliveryWorker(outbox, sender, clock).run_once("binding")
    assert result.state == "sent" and len(sender.sent) == 1


def test_expiry_checks_binding_and_never_cancels_another_binding(tmp_path):
    _, ledger, turn, directory = build_execution(tmp_path)
    with pytest.raises(KeyError):
        ledger.expire("another", turn.turn_id, now_ms=EXPIRES)
    assert query(directory, "SELECT state FROM batches") == [("running",)]


def test_invalid_collected_message_cannot_block_recent_work(tmp_path):
    state = store_at(tmp_path)
    state.ingest("binding", message("invalid"), now_ms=2000)
    with sqlite3.connect(tmp_path / "hosting" / "dws_hosting.sqlite3") as db:
        db.execute("UPDATE inbox SET message_json = '{}' WHERE message_id = 'invalid'")
    assert state.claim_ready("binding", now_ms=6000) is None
    state.ingest("binding", message("fresh", created=6001), now_ms=6001)
    assert state.claim_ready("binding", now_ms=10001).messages[0].message_id == "fresh"
