"""Activity is a pre-proposal audit, never a replacement for receipt replay."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import HARNESS_ACTOR
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.session_messages import (
    OpenApiStageSessionMessages,
)


def service(h, activity):
    return ProductProfileService(
        h.repository,
        h.authorization,
        h.execution,
        h.interaction,
        OpenApiStageSessionMessages(h.bot),
        candidate_skills=h.candidate_skills,
        activity=activity,
    )


@pytest.mark.asyncio
async def test_activity_conflict_preserves_concurrently_committed_receipt(created):
    h = created
    rollout = (await h.service.query_collet_rollout(h.collet.id))[-1]

    def accepted_elsewhere(collet_id, rollout_id, request_id, content, context):
        snapshot = h.repository.locate(rollout_id, "rollout")
        h.repository.save(
            snapshot,
            snapshot.revision,
            receipt=(
                request_id,
                "interactive",
                {"rollout_id": rollout_id, "content": content},
                context,
                {"type": "DO_NOTHING", "message": "already accepted"},
            ),
        )
        raise Conflict("current rollout changed after an identical call")

    recorder = SimpleNamespace(record=Mock(side_effect=accepted_elsewhere))
    products = service(h, recorder)
    result = await products.interactive(rollout.rollout_id, "same-request", "progress?")
    assert result.type is A.DO_NOTHING
    assert result.message == "already accepted"
    h.interaction.propose.assert_not_awaited()
    assert (
        await products.interactive(rollout.rollout_id, "same-request", "progress?")
        == result
    )
    assert recorder.record.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [Conflict("stale activity"), RuntimeError("SQL write failed")]
)
async def test_activity_failure_is_not_swallowed_or_sent_to_planner(created, failure):
    h = created
    rollout = (await h.service.query_collet_rollout(h.collet.id))[-1]
    products = service(h, SimpleNamespace(record=Mock(side_effect=failure)))
    with pytest.raises(type(failure), match=str(failure)):
        await products.interactive(rollout.rollout_id, "new-request", "progress?")
    h.interaction.propose.assert_not_awaited()


@pytest.mark.asyncio
async def test_automated_interaction_never_enters_human_activity_port(created):
    h = created
    rollout = (await h.service.query_collet_rollout(h.collet.id))[-1]
    recorder = SimpleNamespace(
        record=Mock(side_effect=AssertionError("not human input"))
    )
    products = service(h, recorder)
    with actor_context_scope(HARNESS_ACTOR):
        await products.interactive(
            rollout.rollout_id, "system-request", "check the task"
        )
    recorder.record.assert_not_called()
    h.interaction.propose.assert_awaited_once()
