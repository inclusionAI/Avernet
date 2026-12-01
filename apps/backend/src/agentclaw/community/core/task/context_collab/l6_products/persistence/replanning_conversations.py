"""Append-only planner reservations/bindings in the existing scoped Event ledger."""

from dataclasses import asdict
from datetime import datetime, timezone
from uuid import uuid4

from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from ...l2_agent_network.network_refs import PrincipalRef
from ...l4_context_primitives.product_values import positive_id, shape, text
from ...l5_methods.replanning_conversation import ReplanningConversation
from ...l5_methods.rollout_contracts import ExecutionIdentity
from ..product_profile_service.snapshot_codec import canonical, load
from .product_relational_models import ColletRow, EventRow


class SqlReplanningConversations:
    """Share one real planner session across rollouts, callers and processes."""

    def __init__(self, repository) -> None:
        self._repository = repository

    def _root(self, session, axes, collet_id):
        # Serialize the first reservation/binding without holding SQL locks over IO.
        self._repository._query(session, ColletRow, axes).filter_by(
            id=collet_id
        ).with_for_update().one_or_none()
        return self._repository._root(session, collet_id, axes)

    @staticmethod
    def _event(session, axes, root, suffix):
        return (
            session.query(EventRow)
            .filter_by(
                **axes,
                collab_context_id=root.collab_context_id,
                event_id=f"product-replan-v1:{root.id}:{suffix}",
            )
            .one_or_none()
        )

    @staticmethod
    def _append(session, axes, root, suffix, payload, actor_ref):
        now = datetime.now(timezone.utc)
        session.add(
            EventRow(
                **axes,
                collab_context_id=root.collab_context_id,
                event_id=f"product-replan-v1:{root.id}:{suffix}",
                event_kind=f"product_runtime.replanning.{suffix}",
                collet_rollout_id=None,
                collet_stage_rollout_id=None,
                actor_ref=actor_ref,
                visibility="private",
                payload=canonical(payload),
                primitive_type=None,
                parent_event=None,
                context_version_after=None,
                occurred_at=now,
                gmt_create=now,
                gmt_modified=now,
            )
        )

    @staticmethod
    def _payload(event, suffix):
        if (
            event.event_kind != f"product_runtime.replanning.{suffix}"
            or event.collet_rollout_id is not None
            or event.collet_stage_rollout_id is not None
        ):
            raise Invalid("invalid replanning conversation event")
        payload = load(event.payload)
        if (
            type(payload) is not dict
            or payload.get("schema") != f"product-replan-{suffix}@1"
        ):
            raise Invalid("invalid replanning conversation schema")
        return payload

    def _read(self, session, axes, root, event):
        payload = self._payload(event, "reserved")
        shape(
            payload, {"schema", "collet_id", "identity", "message_id", "request_digest"}
        )
        if type(payload["collet_id"]) is not int or payload["collet_id"] != root.id:
            raise Invalid("replanning conversation Collet mismatch")
        shape(payload["identity"], {"bot_id", "owner_id", "lifecycle_stage"})
        for value in (
            *payload["identity"].values(),
            payload["message_id"],
            payload["request_digest"],
        ):
            text(value)
        session_id = None
        bound = self._event(session, axes, root, "bound")
        if bound is not None:
            binding = self._payload(bound, "bound")
            shape(binding, {"schema", "message_id", "session_id"})
            if binding["message_id"] != payload["message_id"]:
                raise Invalid("replanning conversation binding mismatch")
            text(binding["session_id"])
            session_id = binding["session_id"]
        return ReplanningConversation(
            root.id,
            ExecutionIdentity(**payload["identity"]),
            payload["message_id"],
            payload["request_digest"],
            session_id,
        )

    def reserve(self, collet_id, identity, request_digest, context):
        positive_id(collet_id)
        for value in (*asdict(identity).values(), request_digest):
            text(value)
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, collet_id)
            repo.authorization.check(
                "interactive", context, PrincipalRef.from_dict(load(root.actor_ref))
            )
            event = self._event(session, axes, root, "reserved")
            if event is None:
                if self._event(session, axes, root, "bound") is not None:
                    raise Invalid("replanning binding has no reservation")
                payload = {
                    "schema": "product-replan-reserved@1",
                    "collet_id": collet_id,
                    "identity": asdict(identity),
                    "message_id": str(uuid4()),
                    "request_digest": request_digest,
                }
                self._append(
                    session,
                    axes,
                    root,
                    "reserved",
                    payload,
                    canonical(context.actor.to_dict()),
                )
                session.flush()
                event = self._event(session, axes, root, "reserved")
            conversation = self._read(session, axes, root, event)
            if conversation.identity != identity:
                raise Conflict(
                    "configured replanning Bot differs from the Collet conversation"
                )
            if (
                conversation.session_id is None
                and conversation.first_request_digest != request_digest
            ):
                raise Conflict(
                    "replanning session creation is unresolved; retry the original feedback first"
                )
            return conversation

    def bind(self, conversation, session_id):
        text(session_id)
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, conversation.collet_id)
            event = self._event(session, axes, root, "reserved")
            if event is None:
                raise Invalid("replanning conversation was not reserved")
            current = self._read(session, axes, root, event)
            if (
                current.identity != conversation.identity
                or current.first_message_id != conversation.first_message_id
                or current.first_request_digest != conversation.first_request_digest
                or (current.session_id is not None and current.session_id != session_id)
            ):
                raise Conflict("replanning conversation binding cannot change")
            if current.session_id is None:
                self._append(
                    session,
                    axes,
                    root,
                    "bound",
                    {
                        "schema": "product-replan-bound@1",
                        "message_id": current.first_message_id,
                        "session_id": session_id,
                    },
                    event.actor_ref,
                )
