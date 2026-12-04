"""Exercise the interaction target and rollout hard bound on the five-table path."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    Adjustment,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_business_repository_adapter import (
    ProductBusinessRepositoryAdapter,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    EventRow,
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
    install,
    openapi_execution,
)


@pytest.mark.asyncio
async def test_thousand_interactions_allow_five_hundred_rollouts_but_not_another(
    business,
):
    h = business
    TaskConfigModel.__table__.create(h.engine)
    skills = ProductProfileCandidateSkills(
        TaskConfigRepository(h.db), "pre", None, None
    )
    execution, _bot = openapi_execution()
    adapter = ProductBusinessRepositoryAdapter(h.repo)
    interaction = SimpleNamespace(
        propose=AsyncMock(return_value=Adjustment(A.DO_NOTHING, "继续讨论"))
    )
    service = ProductProfileService(
        adapter,
        CandidateAuthorization(),
        execution,
        interaction,
        SimpleNamespace(read=None),
        candidate_skills=skills,
    )
    install(adapter, service)
    with actor_context_scope(h.owner):
        profile = await service.create_product_profile("long-running", h.stages)
        # User JSON that resembles an envelope must remain ordinary initial input.
        original = '{"schema_version":"todo-iteration@1","feedback":"用户原始要求"}'
        collet = await service.create_product_collet(profile.id, original)
        current = adapter.get_collet(collet.id).current_rollout_id
        initial = current
        for index in range(1_000):
            if index == 501:
                interaction.propose.return_value = Adjustment(
                    A.RE_DO, "按已确认需求重做", ("z_design",)
                )
            result = await service.interactive(
                current, f"feedback-{index}", f"反馈 {index}"
            )
            if index < 501:
                assert result.type is A.DO_NOTHING
            else:
                assert result.type is A.RE_DO
                with h.db.orm_session() as session:
                    current = session.get(ColletRow, collet.id).current_rollout_id
        saved = adapter.get_collet(collet.id)
        assert len(saved.rollouts) == 500
        assert saved.rollouts[0].rollout_id == initial
        assert saved.current_rollout_id == current
        assert len(saved.parents) == 499
        assert max(len(r.content.encode("utf-8")) for r in saved.rollouts) < 2_048
        # A new adapter reconstructs all 500 rounds; a fresh request cannot create 501.
        reconstructed = ProductBusinessRepositoryAdapter(h.repo).get_collet(collet.id)
        assert reconstructed.current_rollout_id == current
        assert len(reconstructed.rollouts) == 500
        with pytest.raises(Invalid, match="maximum rollout count"):
            await service.interactive(current, "feedback-1001", "再重做一次")
        # The last successful intervention remains replayable after hitting the cap.
        assert (
            await service.interactive(
                saved.rollouts[-2].rollout_id, "feedback-999", "反馈 999"
            )
            == result
        )
    with h.db.orm_session() as session:
        assert session.query(ColletRolloutRow).count() == 500
        assert (
            session.query(EventRow)
            .filter(EventRow.event_kind == "product_runtime.receipt")
            .count()
            == 1_000
        )
