"""Recover real provider identities from committed dispatch audit facts."""

from dataclasses import asdict

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabEventModel,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)
from ..product_profile_service.snapshot_codec import load


def read_provider_run_ids(session, axes, root, stages) -> dict[int, str]:
    # Inherited CREATE sessions are pending continuations, not delivered runs.
    bound = {
        stage.id: stage
        for stage in stages
        if stage.session_id and stage.status != S.CREATE.value
    }
    if not bound:
        return {}
    events = (
        session.query(ContextCollabEventModel)
        .filter(
            ContextCollabEventModel.avernet_tenant == axes["avernet_tenant"],
            ContextCollabEventModel.env == axes["env"],
            ContextCollabEventModel.event_kind == "product_runtime.stage.dispatched",
            ContextCollabEventModel.collet_stage_rollout_id.in_(bound),
        )
        .all()
    )
    result = {}
    for event in events:
        stage = bound[event.collet_stage_rollout_id]
        payload = load(event.payload)
        if (
            any(
                getattr(event, axis) != axes[axis] for axis in ("avernet_tenant", "env")
            )
            or event.collab_context_id != root.collab_context_id
            or event.collet_rollout_id != stage.collet_rollout_id
            or type(payload) is not dict
            or payload.get("schema") != "product-runtime-stage-audit@1"
            or type(payload.get("stage_rollout_id")) is not int
            or payload.get("stage_rollout_id") != stage.id
            or payload.get("session_id") != stage.session_id
        ):
            raise Invalid("dispatch audit disagrees with the persisted stage")
        # Before provider-generated IDs, the immutable stage key was the run ID.
        # Legacy records have no run_id field and are never rewritten on read.
        run_id = payload.get("run_id", f"stage-execution:{stage.id}")
        text(run_id)
        if stage.id in result and result[stage.id] != run_id:
            raise Conflict("stage has conflicting provider run identities")
        result[stage.id] = run_id
    if result.keys() != bound.keys():
        raise Invalid("bound stage has no dispatch audit")
    return result


def validate_provider_route(stage, owner, record, provider_run_ids):
    """Keep business allocation and provider message identity independent."""
    if record.attempt != f"stage-execution:{stage.stage_rollout_id}":
        raise Conflict("runtime execution key does not match this stage")
    route = record.route
    if route is None:
        return None
    if type(route) is not SessionRoute:
        raise Invalid("runtime route must be a typed SessionRoute")
    expected = SessionRoute(
        "openapi_bot",
        route.session_id,
        stage.assignee_uuid,
        owner.principal_id,
        "online",
        provider_run_ids.get(stage.stage_rollout_id, route.run_id),
    )
    if route != expected:
        raise Conflict("runtime route disagrees with the persisted business stage")
    if any(
        type(value) is not str or not value.strip()
        for value in asdict(expected).values()
    ):
        raise Invalid("runtime route is incomplete")
    return expected
