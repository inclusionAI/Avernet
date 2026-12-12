"""Durable intent ledger encoded in the existing product Event table.

This module keeps the five-table covenant while giving the explicit host worker a
transactional outbox. An intent is an immutable audit row; claim and completion
are child audit rows linked by the existing parent-event chain. The lease is a
timestamp in the claim payload, so process recovery does not require a new table,
control column or physical foreign key.
"""

from hashlib import sha256
from time import time
from uuid import uuid4

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabEventModel as EventRow,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    shape,
)
from ..product_profile_service.snapshot_codec import canonical, load

INTENT_EVENT_KIND = "product_runtime.intent"
CLAIM_EVENT_KIND = "product_runtime.intent.claim"
FINISH_EVENT_KIND = "product_runtime.intent.finish"
FINAL_INTENT_STATES = {"done", "superseded"}


def _event_id(identity: dict) -> str:
    return "product-intent-v1:" + sha256(canonical(identity).encode()).hexdigest()


def append_intent_event(
    session,
    axes: dict,
    root,
    rollout,
    stage,
    context,
    intent: dict,
    revision: int,
    *,
    eligible_at: int = 0,
) -> None:
    """Append one pending runtime intent under the already-held root lock."""
    if type(intent) is not dict or type(intent.get("kind")) is not str:
        raise Invalid("runtime intent must be a typed object with a kind")
    allowed = {
        "advance",
        "advance-cand",
        "control",
        "select",
        "adapt",
        "notify",
        "cancel",
        "reconcile",
    }
    if intent["kind"] not in allowed:
        raise Invalid("unsupported runtime intent kind")
    payload = {
        "schema": "product-runtime-intent@1",
        "collet_id": root.id,
        "rollout_id": rollout.id,
        "stage_id": stage.id if stage is not None else None,
        "revision": revision,
        "eligible_at": eligible_at,
        "intent": intent,
    }
    identity = {
        "avernet_tenant": axes["avernet_tenant"],
        "env": axes["env"],
        **payload,
    }
    event_id = _event_id(identity)
    exists = (
        session.query(EventRow)
        .filter(EventRow.avernet_tenant == axes["avernet_tenant"])
        .filter(EventRow.env == axes["env"])
        .filter(EventRow.collab_context_id == root.collab_context_id)
        .filter(EventRow.event_id == event_id)
        .one_or_none()
    )
    if exists is not None:
        return
    now = _dt_now()
    session.add(
        EventRow(
            **axes,
            collab_context_id=root.collab_context_id,
            event_id=event_id,
            collet_rollout_id=rollout.id,
            collet_stage_rollout_id=stage.id if stage is not None else None,
            event_kind=INTENT_EVENT_KIND,
            actor_ref=canonical(context.actor.to_dict()),
            visibility="private",
            payload=canonical(payload),
            context_version_after=revision,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )


def append_intent_claim(
    session,
    axes: dict,
    intent_row: EventRow,
    *,
    lease_seconds: int = 300,
) -> str:
    """Create a leased claim child event and return its event ID as the fence."""
    now = int(time())
    payload = {
        "schema": "product-runtime-intent-claim@1",
        "claimed_at": now,
        "lease_until": now + lease_seconds,
    }
    event_id = "product-intent-claim-v1:" + uuid4().hex
    stamp = _dt_now()
    session.add(
        EventRow(
            **axes,
            collab_context_id=intent_row.collab_context_id,
            event_id=event_id,
            collet_rollout_id=intent_row.collet_rollout_id,
            collet_stage_rollout_id=intent_row.collet_stage_rollout_id,
            parent_event=intent_row.event_id,
            event_kind=CLAIM_EVENT_KIND,
            actor_ref=intent_row.actor_ref,
            visibility="private",
            payload=canonical(payload),
            context_version_after=intent_row.context_version_after,
            occurred_at=stamp,
            gmt_create=stamp,
            gmt_modified=stamp,
        )
    )
    return event_id


def append_intent_finish(
    session,
    axes: dict,
    intent_row: EventRow,
    state: str,
    claim_id: str,
) -> None:
    """Append the terminal or retry outcome of a claimed intent."""
    if type(state) is not str or not state.strip():
        raise Invalid("intent completion state is required")
    if type(claim_id) is not str or not claim_id.strip():
        raise Invalid("intent completion requires its claim ID")
    retry_at = int(time()) + 5 if state == "requested" else 0
    payload = {
        "schema": "product-runtime-intent-finish@1",
        "state": state,
        "claim_id": claim_id,
        "retry_at": retry_at,
    }
    event_id = "product-intent-finish-v1:" + uuid4().hex
    stamp = _dt_now()
    session.add(
        EventRow(
            **axes,
            collab_context_id=intent_row.collab_context_id,
            event_id=event_id,
            collet_rollout_id=intent_row.collet_rollout_id,
            collet_stage_rollout_id=intent_row.collet_stage_rollout_id,
            parent_event=intent_row.event_id,
            event_kind=FINISH_EVENT_KIND,
            actor_ref=intent_row.actor_ref,
            visibility="private",
            payload=canonical(payload),
            context_version_after=intent_row.context_version_after,
            occurred_at=stamp,
            gmt_create=stamp,
            gmt_modified=stamp,
        )
    )


def _children(session, axes, intent_id: str):
    return (
        session.query(EventRow)
        .filter(EventRow.avernet_tenant == axes["avernet_tenant"])
        .filter(EventRow.env == axes["env"])
        .filter(EventRow.collab_context_id == intent_id[0])
        .filter(EventRow.parent_event == intent_id[1])
        .all()
    )


def _claim_pending(payload: dict, children, now: int) -> bool:
    claims = []
    finishes = []
    for row in children:
        if row.event_kind == CLAIM_EVENT_KIND:
            claims.append(row)
        elif row.event_kind == FINISH_EVENT_KIND:
            finishes.append(row)
    latest_claim = None if not claims else max(claims, key=lambda row: row.id)
    latest_finish = None if not finishes else max(finishes, key=lambda row: row.id)
    if latest_claim is not None:
        claim_payload = load(latest_claim.payload)
        shape(claim_payload, {"schema", "claimed_at", "lease_until"})
        if int(claim_payload["lease_until"]) > now:
            return False
    if latest_finish is not None:
        finish_payload = load(latest_finish.payload)
        shape(finish_payload, {"schema", "state", "claim_id", "retry_at"})
        if finish_payload["state"] in FINAL_INTENT_STATES:
            return False
        if latest_claim is None or finish_payload["claim_id"] != latest_claim.event_id:
            return False
        if int(finish_payload["retry_at"]) > now:
            return False
    return int(payload["eligible_at"]) <= now


def intent_claimable(session, axes: dict, intent_row: EventRow) -> bool:
    """Return whether this audited intent can be leased right now."""
    payload = load(intent_row.payload)
    shape(
        payload,
        {
            "schema",
            "collet_id",
            "rollout_id",
            "stage_id",
            "revision",
            "eligible_at",
            "intent",
        },
    )
    children = _children(
        session, axes, (intent_row.collab_context_id, intent_row.event_id)
    )
    return _claim_pending(payload, children, int(time()))


def pending_event_intents(session, axes: dict, limit: int) -> list[dict]:
    """Return retryable intent payloads bounded by the caller's limit."""
    now = int(time())
    result: list[dict] = []
    rows = (
        session.query(EventRow)
        .filter(EventRow.avernet_tenant == axes["avernet_tenant"])
        .filter(EventRow.env == axes["env"])
        .filter(EventRow.event_kind == INTENT_EVENT_KIND)
        .order_by(EventRow.id)
        .yield_per(100)
    )
    for row in rows:
        payload = load(row.payload)
        shape(
            payload,
            {
                "schema",
                "collet_id",
                "rollout_id",
                "stage_id",
                "revision",
                "eligible_at",
                "intent",
            },
        )
        if payload["schema"] != "product-runtime-intent@1":
            raise Invalid("product intent event has an invalid schema")
        children = _children(session, axes, (row.collab_context_id, row.event_id))
        if not _claim_pending(payload, children, now):
            continue
        result.append(
            {
                "id": row.id,
                **payload["intent"],
                "collet_id": int(payload["collet_id"]),
                "rollout_id": int(payload["rollout_id"]),
                "stage_id": payload["stage_id"],
                "revision": int(payload["revision"]),
            }
        )
        if len(result) >= limit:
            break
    return result


def _dt_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)
