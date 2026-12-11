"""Product audit records, isolated from L4 reducers and Task versions.

Progress facts, operation receipts and scheduling intents share the business
transaction. A receipt replay never appends a second progress fact.
"""

from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabEventModel,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    text,
)
from ..product_profile_service.snapshot_codec import canonical


def feedback_event_id(axes: dict, context, interactive_uuid: str) -> str:
    text(interactive_uuid, maximum=128)
    actor_key = sha256(canonical(context.actor.to_dict()).encode()).hexdigest()
    identity = {
        "schema": "product-feedback-id@1",
        "avernet_tenant": axes["avernet_tenant"],
        "env": axes["env"],
        "actor_key": actor_key,
        "interactive_uuid": interactive_uuid,
    }
    return "product-feedback-v1:" + sha256(canonical(identity).encode()).hexdigest()


def append_creation_event(session, axes: dict, collet, rollout, context) -> None:
    if collet.current_rollout_id != rollout.id or rollout.collet_id != collet.id:
        raise Invalid("creation audit has an inconsistent parent chain")
    now = datetime.now(timezone.utc)
    session.add(
        ContextCollabEventModel(
            **axes,
            collab_context_id=collet.collab_context_id,
            event_id=f"product-v2:{collet.id}:{uuid4().hex}:0",
            event_kind="product_runtime.collet.created",
            collet_rollout_id=rollout.id,
            collet_stage_rollout_id=None,
            actor_ref=canonical(context.actor.to_dict()),
            visibility="private",
            payload=canonical(
                {
                    "schema": "product-runtime-audit@1",
                    "profile_id": collet.product_profile_id,
                }
            ),
            primitive_type=None,
            parent_event=None,
            context_version_after=None,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )


def _stage_event_id(stage_id: int, kind: str, revision: int) -> str:
    identity = {
        "schema": "product-stage-event-id@1",
        "stage_id": stage_id,
        "kind": kind,
        "revision": revision,
    }
    return "product-v2:" + sha256(canonical(identity).encode()).hexdigest()


def append_stage_event(
    session,
    axes: dict,
    collet,
    rollout,
    stage,
    kind: str,
    payload: dict,
) -> None:
    if (
        stage.collet_rollout_id != rollout.id
        or rollout.collet_id != collet.id
        or collet.current_rollout_id != rollout.id
    ):
        raise Invalid("stage audit has an inconsistent parent chain")
    revision = int(payload["revision"])
    now = datetime.now(timezone.utc)
    session.add(
        ContextCollabEventModel(
            **axes,
            collab_context_id=collet.collab_context_id,
            event_id=_stage_event_id(stage.id, kind, revision),
            event_kind=f"product_runtime.stage.{kind}",
            collet_rollout_id=rollout.id,
            collet_stage_rollout_id=stage.id,
            actor_ref=collet.actor_ref,
            visibility="private",
            payload=canonical(
                {
                    "schema": "product-runtime-stage-audit@1",
                    "stage_rollout_id": stage.id,
                    **payload,
                }
            ),
            primitive_type=None,
            parent_event=None,
            context_version_after=revision,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )


def receipt_event_id(
    axes: dict, context, request_id: str, operation: str, payload: dict
) -> str:
    text(request_id, maximum=128)
    text(operation, maximum=128)
    actor_key = sha256(canonical(context.actor.to_dict()).encode()).hexdigest()
    request_digest = sha256(canonical(payload).encode()).hexdigest()
    identity = {
        "schema": "product-receipt-id@1",
        "avernet_tenant": axes["avernet_tenant"],
        "env": axes["env"],
        "actor_key": actor_key,
        "request_id": request_id,
        "operation": operation,
        "request_digest": request_digest,
    }
    return "product-receipt-v1:" + sha256(canonical(identity).encode()).hexdigest()


def append_receipt_event(
    session,
    axes: dict,
    collet,
    context,
    request_id: str,
    operation: str,
    payload: dict,
    result: dict,
    revision: int,
) -> None:
    if operation == "progress":
        _append_progress_event(
            session, axes, collet, context, request_id, payload, revision
        )
    if operation == "interactive" and result.get("type") == "SHUTDOWN":
        _append_stop_event(session, axes, collet, context, revision)
    now = datetime.now(timezone.utc)
    session.add(
        ContextCollabEventModel(
            **axes,
            collab_context_id=collet.collab_context_id,
            event_id=receipt_event_id(axes, context, request_id, operation, payload),
            event_kind="product_runtime.receipt",
            collet_rollout_id=collet.current_rollout_id,
            collet_stage_rollout_id=None,
            actor_ref=canonical(context.actor.to_dict()),
            visibility="private",
            payload=canonical(
                {
                    "schema": "product-runtime-receipt@1",
                    "request_id": request_id,
                    "operation": operation,
                    "request_digest": sha256(canonical(payload).encode()).hexdigest(),
                    "actor_key": sha256(
                        canonical(context.actor.to_dict()).encode()
                    ).hexdigest(),
                    "result": result,
                }
            ),
            primitive_type=None,
            parent_event=None,
            context_version_after=revision,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )


def _append_progress_event(
    session, axes, collet, context, request_id, payload, revision
):
    """Store the verified fact and real Bot provenance in the same receipt UoW."""
    from .product_relational_models import ColletRolloutRow, StageRolloutRow

    event = payload["event"]
    stage = session.get(StageRolloutRow, event["stage_rollout_id"])
    rollout = session.get(ColletRolloutRow, collet.current_rollout_id)
    if (
        stage is None
        or rollout is None
        or stage.collet_rollout_id != rollout.id
        or rollout.collet_id != collet.id
        or any(
            getattr(row, axis) != axes[axis]
            for row in (stage, rollout)
            for axis in ("avernet_tenant", "env")
        )
    ):
        raise Invalid("progress audit has an inconsistent parent chain")
    now = datetime.now(timezone.utc)
    session.add(
        ContextCollabEventModel(
            **axes,
            collab_context_id=collet.collab_context_id,
            event_id=_stage_event_id(stage.id, "progress", revision),
            event_kind="product_runtime.stage.progress",
            collet_rollout_id=rollout.id,
            collet_stage_rollout_id=stage.id,
            actor_ref=canonical(context.actor.to_dict()),
            visibility="private",
            payload=canonical(
                {
                    "schema": "product-runtime-progress@1",
                    "request_id": request_id,
                    **payload,
                    # Audit the server's CAS base, not a caller claim or
                    # part of the revision-independent receipt identity.
                    "revision": revision - 1,
                }
            ),
            primitive_type=None,
            parent_event=None,
            context_version_after=revision,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )


def _stop_event_id(collet) -> str:
    return f"product-stop-v1:{collet.id}:{collet.current_rollout_id}"


def product_stopped(session, axes: dict, collet) -> bool:
    """Reconstruct a stop without scanning receipts or changing lifecycle statuses."""
    return (
        session.query(ContextCollabEventModel.id)
        .filter_by(
            **axes,
            collab_context_id=collet.collab_context_id,
            collet_rollout_id=collet.current_rollout_id,
            event_id=_stop_event_id(collet),
            event_kind="product_runtime.stopped",
        )
        .first()
        is not None
    )


def _append_stop_event(session, axes, collet, context, revision) -> None:
    now = datetime.now(timezone.utc)
    session.add(
        ContextCollabEventModel(
            **axes,
            collab_context_id=collet.collab_context_id,
            event_id=_stop_event_id(collet),
            event_kind="product_runtime.stopped",
            collet_rollout_id=collet.current_rollout_id,
            collet_stage_rollout_id=None,
            actor_ref=canonical(context.actor.to_dict()),
            visibility="private",
            payload=canonical({"schema": "product-runtime-stop@1"}),
            primitive_type=None,
            parent_event=None,
            context_version_after=revision,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )


def clarification_event_id(kind: str, clarification_ref: str) -> str:
    text(kind, maximum=16)
    text(clarification_ref, maximum=64)
    return f"product-clarification-{kind}-v1:{clarification_ref}"


def append_clarification_event(
    session,
    axes: dict,
    collet,
    rollout,
    stage,
    context,
    *,
    kind: str,
    clarification_ref: str,
    payload: dict,
    revision: int,
) -> None:
    if kind not in {"required", "result", "closed"}:
        raise Invalid("invalid clarification event kind")
    if (
        stage.collet_rollout_id != rollout.id
        or rollout.collet_id != collet.id
        or collet.current_rollout_id != rollout.id
    ):
        raise Invalid("clarification audit has an inconsistent parent chain")
    now = datetime.now(timezone.utc)
    session.add(
        ContextCollabEventModel(
            **axes,
            collab_context_id=collet.collab_context_id,
            event_id=clarification_event_id(kind, clarification_ref),
            event_kind=f"product_runtime.clarification.{kind}",
            collet_rollout_id=rollout.id,
            collet_stage_rollout_id=stage.id,
            actor_ref=canonical(context.actor.to_dict()),
            visibility="private",
            payload=canonical(payload),
            primitive_type=None,
            parent_event=None,
            context_version_after=revision,
            occurred_at=now,
            gmt_create=now,
            gmt_modified=now,
        )
    )
