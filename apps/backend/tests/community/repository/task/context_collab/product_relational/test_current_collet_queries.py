"""Focused current-only Collet rollout SQL query tests."""

from types import SimpleNamespace

import pytest

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_business_repository_adapter import (
    ProductBusinessRepositoryAdapter,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_skills import (
    ProductProfileCandidateSkills,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)
from agentclaw.community.core.task.task_config.orm import TaskConfigModel
from agentclaw.community.core.task.task_config.repository import TaskConfigRepository
from tests.community.repository.task.context_collab.product_relational.test_service_adapter import (
    CandidateAuthorization,
    RetryInteraction,
    install,
    openapi_execution,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def candidate_skills(business):
    TaskConfigModel.__table__.create(business.engine, checkfirst=True)
    business.candidate_skills = ProductProfileCandidateSkills(
        TaskConfigRepository(business.db), "pre", None, None
    )


async def test_current_only_query_uses_the_focused_relational_surface(
    business, monkeypatch
):
    h = business
    execution, _ = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        RetryInteraction(),
        SimpleNamespace(read=None),
        candidate_skills=h.candidate_skills,
    )
    install(adapter, service)

    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("coding", h.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        before = await service.query_collet_rollout(collet.id)
        first_id = before.current_rollout_id

    with h.db.orm_session() as session:
        stage = (
            session.query(StageRolloutRow)
            .filter(StageRolloutRow.collet_rollout_id == first_id)
            .all()[0]
        )
        stage.status = StatusEnum.RUN_FAILED.value
        stage.error_msg = "runtime failure"
        session.get(ColletRolloutRow, first_id).status = StatusEnum.RUN_FAILED.value
        root = session.get(ColletRow, collet.id)
        root.status = StatusEnum.RUN_FAILED.value

    with actor_context_scope(h.owner):
        await service.interactive(first_id, "redo-focused", "please retry")
        complete = await service.query_collet_rollout(collet.id)

        def fail_full_aggregate_read(*args, **kwargs):
            pytest.fail("focused query must not load the full aggregate")

        monkeypatch.setattr(h.repo, "_read", fail_full_aggregate_read)
        monkeypatch.setattr(adapter, "get_collet", fail_full_aggregate_read)
        focused = await service.query_collet_rollout(collet.id, False)

    assert len(complete) == 2
    assert len(focused) == 1
    current_id = complete.current_rollout_id
    assert current_id != first_id
    assert focused.current_rollout_id == current_id
    assert focused.revision == complete.revision
    assert focused.stopped == complete.stopped
    assert focused.multi_rollout_control == complete.multi_rollout_control
    assert focused[0] == next(
        rollout for rollout in complete if rollout.rollout_id == current_id
    )
