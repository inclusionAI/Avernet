"""Atomic bounded human-successor creation for the five-table repository."""

from dataclasses import asdict

from ...errors import ContextCollabValidationError as Invalid
from ...l4_context_primitives.product_status import AdjustTypeEnum as A, StatusEnum as S
from ...l4_context_primitives.product_values import text
from ...l5_methods.replanning_context import decode_replanning_context
from ..product_profile_service.configuration import multi_policy
from .product_relational_models import ColletRolloutRow, StageRolloutRow
from .runtime_event_writer import append_stage_event
from .runtime_provider_routes import read_provider_routes


def append_successor(
    repository, session, axes, root, snapshot, context, successor, revision
):
    """Create the next bounded rollout after an accepted human adjustment."""
    if type(successor) is not tuple or len(successor) != 2:
        raise Invalid("human adjustment requires successor content and stages")
    content, affected = successor
    text(content)
    if type(affected) not in {tuple, set, list} or not affected:
        raise Invalid("human adjustment requires affected stage names")
    spec_names = {stage.name for stage in snapshot.specs}
    if not set(affected) <= spec_names:
        raise Invalid("human adjustment names an unknown stage")
    stored_profile = repository._profile(session, root.product_profile_id, axes)
    selected_multi = multi_policy(stored_profile.definition.composition)
    maximum = selected_multi.limits.max_rollouts if selected_multi is not None else 32
    last = (
        repository._query(session, ColletRolloutRow, axes)
        .filter(ColletRolloutRow.collet_id == root.id)
        .order_by(ColletRolloutRow.ordinal.desc())
        .first()
    )
    if last is None:
        raise Invalid("missing predecessor rollout for human adjustment")
    if last.ordinal >= maximum:
        raise Invalid("human adjustment exceeds the maximum rollout count")
    rollout = ColletRolloutRow(
        **axes,
        collet_id=root.id,
        ordinal=last.ordinal + 1,
        predecessor_id=last.id,
        content=content,
        status=S.CREATE.value,
    )
    session.add(rollout)
    session.flush()
    iteration = decode_replanning_context(content)
    predecessors = (
        {
            row.name: row
            for row in (
                repository._query(session, StageRolloutRow, axes)
                .filter(StageRolloutRow.collet_rollout_id == last.id)
                .all()
            )
        }
        if iteration is not None
        else {}
    )
    predecessor_routes = read_provider_routes(
        session, axes, root, predecessors.values()
    )
    successor_stage = None
    carried = []
    carried_rows = []
    for spec in snapshot.specs:
        predecessor = predecessors.get(spec.name)
        if (
            iteration is not None
            and iteration.decision(spec.name).type is A.DO_NOTHING
            and predecessor is not None
            and predecessor.status == S.ACCEPTANCE_SUCCEED.value
        ):
            # The accepted result is carried forward untouched; the cascade
            # repair already floored uncarryable DO_NOTHING decisions to
            # RE_DO, so a persisted carry decision always has evidence here.
            route = predecessor_routes.get(predecessor.id)
            stage = StageRolloutRow(
                **axes,
                collet_rollout_id=rollout.id,
                name=spec.name,
                status=predecessor.status,
                input=predecessor.input,
                acceptances=predecessor.acceptances,
                artifacts=predecessor.artifacts,
                error_msg=predecessor.error_msg,
                # No execution was dispatched for this row. Legacy readers
                # must not mistake inherited evidence for a bound/unknown run.
                assignee_type="" if route else predecessor.assignee_type,
                assignee_uuid="" if route else predecessor.assignee_uuid,
                session_id="",
            )
            carried.append(spec.name)
            carried_rows.append((stage, predecessor))
        else:
            stage = StageRolloutRow(
                **axes,
                collet_rollout_id=rollout.id,
                name=spec.name,
                status=S.CREATE.value,
                input=content,
                acceptances="[]",
                artifacts="[]",
                error_msg="",
                assignee_type="",
                assignee_uuid="",
                session_id=(
                    predecessors[spec.name].session_id
                    if iteration is not None and iteration.reuses_session(spec.name)
                    else ""
                ),
            )
        session.add(stage)
        session.flush()
        if successor_stage is None:
            successor_stage = stage
    root.current_rollout_id = rollout.id
    root.status = S.CREATE.value
    for stage, predecessor in carried_rows:
        route = predecessor_routes.get(predecessor.id)
        if route is not None:
            # A carried stage keeps its accepted evidence and the predecessor's
            # provider identity, but the Bot never sees a new send for it, so
            # the inherited route is audited as a carry, never as a dispatch.
            append_stage_event(
                session,
                axes,
                root,
                rollout,
                stage,
                "carried",
                {
                    "revision": revision,
                    "status": predecessor.status,
                    "assignee_type": "bot",
                    "assignee_uuid": route.bot_id,
                    "session_id": route.session_id,
                    "run_id": route.run_id,
                    "route": asdict(route),
                    "reused_from": predecessor.id,
                    "schema": "product-runtime-stage-audit@2",
                },
            )
    append_stage_event(
        session,
        axes,
        root,
        rollout,
        successor_stage,
        "successor_created",
        {
            "revision": revision,
            "ordinal": rollout.ordinal,
            "predecessor_id": last.id,
            "affected_stages": sorted(set(affected)),
            "carried_stages": sorted(carried),
        },
    )
