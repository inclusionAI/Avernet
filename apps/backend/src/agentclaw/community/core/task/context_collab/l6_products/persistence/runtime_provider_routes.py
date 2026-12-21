"""Recover real provider identities from committed dispatch audit facts."""

from dataclasses import asdict, fields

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
    shape,
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)
from ..product_profile_service.snapshot_codec import load


def read_provider_routes(session, axes, root, stages) -> dict[int, SessionRoute]:
    # Inherited CREATE sessions are pending continuations, not delivered runs.
    stages = {stage.id: stage for stage in stages if stage.status != S.CREATE.value}
    bound = {stage.id: stage for stage in stages.values() if stage.session_id}
    if not stages:
        return {}
    events = (
        session.query(ContextCollabEventModel)
        .filter(
            ContextCollabEventModel.avernet_tenant == axes["avernet_tenant"],
            ContextCollabEventModel.env == axes["env"],
            ContextCollabEventModel.event_kind.in_(
                (
                    "product_runtime.stage.dispatched",
                    "product_runtime.stage.resumed",
                    # A carried stage never receives a send in this rollout;
                    # its audit binds the predecessor's route to the new row.
                    "product_runtime.stage.carried",
                )
            ),
            ContextCollabEventModel.collet_stage_rollout_id.in_(stages),
        )
        .order_by(ContextCollabEventModel.id.asc())
        .all()
    )
    result: dict[int, SessionRoute] = {}
    revisions: dict[int, int] = {}
    for event in events:
        stage = stages[event.collet_stage_rollout_id]
        kind = event.event_kind.rsplit(".", 1)[-1]
        if not stage.session_id and kind != "carried":
            continue
        payload = load(event.payload)
        carried = kind == "carried" and not stage.session_id
        if carried and (
            stage.status != S.ACCEPTANCE_SUCCEED.value
            or stage.assignee_type
            or stage.assignee_uuid
            or type(payload) is not dict
            or payload.get("assignee_type") != "bot"
        ):
            raise Invalid("carried audit disagrees with the persisted stage")
        if (
            any(
                getattr(event, axis) != axes[axis] for axis in ("avernet_tenant", "env")
            )
            or event.collab_context_id != root.collab_context_id
            or event.collet_rollout_id != stage.collet_rollout_id
            or type(payload) is not dict
            or payload.get("schema")
            not in ("product-runtime-stage-audit@1", "product-runtime-stage-audit@2")
            or type(payload.get("stage_rollout_id")) is not int
            or payload.get("stage_rollout_id") != stage.id
            or (not carried and payload.get("session_id") != stage.session_id)
            or type(payload.get("revision")) is not int
        ):
            raise Invalid("dispatch audit disagrees with the persisted stage")
        if (
            kind in {"resumed", "carried"}
            and payload["schema"] != "product-runtime-stage-audit@2"
        ):
            raise Invalid("resume/carry audit lacks the actual provider route")
        if (
            payload["schema"] == "product-runtime-stage-audit@2"
            and not {"route", "run_id"} <= payload.keys()
        ):
            raise Invalid("dispatch audit lacks the actual provider route")
        # Before provider-generated IDs, the immutable stage key was the run ID.
        # Legacy records have no run_id field and are never rewritten on read.
        run_id = payload.get("run_id", f"stage-execution:{stage.id}")
        text(run_id)
        if "route" in payload:
            raw_route = payload["route"]
            shape(raw_route, {field.name for field in fields(SessionRoute)})
            route = SessionRoute(**raw_route)
        else:
            # Old dispatches only supported same-owner execution. Never resolve
            # historical routes from a Bot's potentially changed current owner.
            owner = load(root.actor_ref)["principal_id"]
            route = SessionRoute(
                "openapi_bot",
                stage.session_id,
                stage.assignee_uuid,
                owner,
                "online",
                run_id,
            )
        if (
            route.provider != "openapi_bot"
            or route.session_id != payload.get("session_id")
            or route.bot_id
            != (payload.get("assignee_uuid") if carried else stage.assignee_uuid)
            or route.lifecycle_stage != "online"
            or route.run_id != run_id
        ):
            raise Invalid("dispatch route disagrees with the persisted stage")
        for value in asdict(route).values():
            text(value)
        previous = result.get(stage.id)
        if previous is None:
            if kind not in {"dispatched", "carried"}:
                raise Invalid("bound stage has no initial dispatch audit")
        else:
            if (
                kind != "resumed"
                or payload["revision"] <= revisions[stage.id]
                or (
                    route.provider,
                    route.session_id,
                    route.bot_id,
                    route.owner_id,
                    route.lifecycle_stage,
                )
                != (
                    previous.provider,
                    previous.session_id,
                    previous.bot_id,
                    previous.owner_id,
                    previous.lifecycle_stage,
                )
            ):
                raise Conflict("stage has conflicting provider route identities")
        result[stage.id] = route
        revisions[stage.id] = payload["revision"]
    if not bound.keys() <= result.keys():
        raise Invalid("bound stage has no dispatch audit")
    return result


def validate_provider_route(stage, record, provider_routes):
    """Validate actual execution identity without equating Bot and Collet owners."""
    if record.attempt != f"stage-execution:{stage.stage_rollout_id}":
        raise Conflict("runtime execution key does not match this stage")
    route = record.route
    if route is None:
        return None
    if type(route) is not SessionRoute:
        raise Invalid("runtime route must be a typed SessionRoute")
    bot_id, _, explicit_owner = stage.assignee_uuid.partition(":")
    if (
        stage.assignee_type != "bot"
        or route.provider != "openapi_bot"
        or route.bot_id != bot_id
        or (explicit_owner and route.owner_id != explicit_owner)
        or route.lifecycle_stage != "online"
        or route.session_id != stage.session_id
        or (
            stage.stage_rollout_id in provider_routes
            and route != provider_routes[stage.stage_rollout_id]
        )
    ):
        raise Conflict("runtime route disagrees with the persisted business stage")
    for value in asdict(route).values():
        text(value)
    return route
