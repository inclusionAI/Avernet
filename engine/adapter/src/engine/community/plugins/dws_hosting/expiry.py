"""Silent expiry of unsent work, including databases created before this policy."""

from pydantic import ValidationError

from engine.community.kernel.dws_freshness import (
    MESSAGE_MAX_AGE_MS,
    message_is_fresh,
    turn_is_fresh,
)
from engine.community.kernel.dws_hosting import DirectMessage, Turn


def fresh_messages(db, batch_id: str, now_ms: int) -> list[DirectMessage]:
    messages = []
    for row in db.execute(
        "SELECT message_json FROM inbox WHERE batch_id = ?", (batch_id,)
    ):
        try:
            message = DirectMessage.model_validate_json(row[0])
        except ValidationError:
            continue
        if message_is_fresh(message.created_at_ms, now_ms):
            messages.append(message)
    return messages


def expire_turn(
    db, binding_id: str, turn_id: str, now_ms: int, *, before_dispatch=False
) -> bool:
    batch = db.execute(
        "SELECT * FROM batches WHERE binding_id = ? AND batch_id = ?",
        (binding_id, turn_id),
    ).fetchone()
    if batch is None:
        raise KeyError("hosting turn not found")
    try:
        if turn_is_fresh(Turn.model_validate_json(batch["snapshot_json"]), now_ms):
            return False
    except ValidationError:
        pass
    execution = db.execute(
        "SELECT state FROM executions WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    delivery = db.execute(
        "SELECT state FROM outbox WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    # Expiry is not proof that an external effect did not happen or has ended.
    if delivery and delivery[0] not in ("queued", "claimed", "cancelled"):
        return True
    if execution and execution[0] in ("dispatching", "accepted", "unknown"):
        if not (before_dispatch and execution[0] == "dispatching"):
            return True
    db.execute(
        """UPDATE executions SET state = 'cancelled', reason = 'message_expired'
        WHERE turn_id = ? AND state != 'cancelled'""",
        (turn_id,),
    )
    db.execute(
        """UPDATE outbox SET state = 'cancelled', reason = 'message_expired',
        lease_until_ms = 0, updated_ms = ? WHERE turn_id = ? AND state IN ('queued','claimed')""",
        (now_ms, turn_id),
    )
    db.execute("UPDATE batches SET state = 'cancelled' WHERE batch_id = ?", (turn_id,))
    return True


def retire_expired(db, binding_id: str, now_ms: int) -> None:
    cutoff = now_ms - MESSAGE_MAX_AGE_MS
    db.execute(
        "DELETE FROM intake_hints WHERE binding_id = ? AND created_ms <= ?",
        (binding_id, cutoff),
    )
    db.execute(
        """DELETE FROM deferred_inbox WHERE binding_id = ? AND EXISTS (
        SELECT 1 FROM inbox i WHERE i.binding_id = deferred_inbox.binding_id
        AND i.conversation_id = deferred_inbox.conversation_id AND i.message_id = deferred_inbox.message_id
        AND CASE WHEN json_valid(i.message_json) THEN
            COALESCE(json_extract(i.message_json, '$.created_at_ms'), 0) <= ?
            OR json_extract(i.message_json, '$.created_at_ms') > ? ELSE 1 END)""",
        (binding_id, cutoff, now_ms),
    )
    rows = db.execute(
        "SELECT batch_id FROM batches WHERE binding_id = ? AND state IN ('collecting','ready')",
        (binding_id,),
    ).fetchall()
    for row in rows:
        if not fresh_messages(db, row[0], now_ms):
            db.execute(
                "UPDATE batches SET state = 'cancelled' WHERE batch_id = ?", (row[0],)
            )
    # Terminal history and uncertain effects are not reclaimed as unsent work.
    rows = db.execute(
        """SELECT b.batch_id FROM batches b LEFT JOIN executions e ON e.turn_id = b.batch_id
        LEFT JOIN outbox o ON o.turn_id = b.batch_id WHERE b.binding_id = ?
        AND b.snapshot_json IS NOT NULL AND (b.state IN ('running','unknown')
            OR (b.state = 'completed' AND e.state = 'manual' AND o.turn_id IS NULL
                AND json_extract(e.invocation_json, '$.scope.decision') = 'allow')
            OR o.state IN ('queued','claimed'))
        AND (e.state IS NULL OR e.state IN ('received','resolved','manual'))
        AND (o.state IS NULL OR o.state IN ('queued','claimed'))""",
        (binding_id,),
    ).fetchall()
    for row in rows:
        expire_turn(db, binding_id, row[0], now_ms)
