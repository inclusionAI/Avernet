"""Atomic bounded human-successor creation for the five-table repository."""

from ...errors import ContextCollabValidationError as Invalid
from ...l4_context_primitives.product_status import StatusEnum as S
from ...l4_context_primitives.product_values import text
from ...l5_methods.replanning_context import decode_replanning_context
from ..product_profile_service.configuration import multi_policy
from .product_relational_models import ColletRolloutRow, StageRolloutRow
from .runtime_event_writer import append_stage_event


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
    previous = {stage.name: stage for stage in snapshot.current().stages}
    successor_stage = None
    for spec in snapshot.specs:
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
                previous[spec.name].session_id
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
        },
    )
