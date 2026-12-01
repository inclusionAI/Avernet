"""Record actual human input before a possibly slow/failing planning call."""

from datetime import datetime, timezone
from hashlib import sha256

from ...errors import ContextCollabVersionConflict as Conflict
from ...l2_agent_network.network_refs import PrincipalRef
from ..product_profile_service.snapshot_codec import canonical, load
from .product_relational_models import ColletRow, EventRow
from .product_relational_repository import SqlProductBusinessRepository
from .runtime_event_writer import feedback_event_id


class SqlProductInteractionActivity:
    def __init__(self, repository: SqlProductBusinessRepository) -> None:
        self._repository = repository

    def record(self, collet_id, rollout_id, request_id, content, context) -> None:
        if context.actor.principal_type != "human":
            return
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            repo._query(session, ColletRow, axes).filter_by(
                id=collet_id
            ).with_for_update().one_or_none()
            root = repo._root(session, collet_id, axes)
            repo.authorization.check(
                "interactive", context, PrincipalRef.from_dict(load(root.actor_ref))
            )
            if root.current_rollout_id != rollout_id:
                raise Conflict("interaction activity belongs to a stale rollout")
            event_id = feedback_event_id(axes, context, request_id)
            payload = {
                "schema": "product-interaction-received@1",
                "request_id": request_id,
                "request_digest": sha256(
                    canonical({"rollout_id": rollout_id, "content": content}).encode()
                ).hexdigest(),
            }
            existing = (
                repo._query(session, EventRow, axes)
                .filter_by(event_id=event_id)
                .one_or_none()
            )
            if existing is not None:
                if (
                    existing.collab_context_id != root.collab_context_id
                    or existing.collet_rollout_id != rollout_id
                    or existing.event_kind != "product_runtime.interaction.received"
                    or load(existing.payload) != payload
                ):
                    raise Conflict("interaction UUID has different input")
                return
            now = datetime.now(timezone.utc)
            session.add(
                EventRow(
                    **axes,
                    collab_context_id=root.collab_context_id,
                    event_id=event_id,
                    event_kind="product_runtime.interaction.received",
                    collet_rollout_id=rollout_id,
                    actor_ref=canonical(context.actor.to_dict()),
                    visibility="private",
                    payload=canonical(payload),
                    occurred_at=now,
                    gmt_create=now,
                    gmt_modified=now,
                )
            )
