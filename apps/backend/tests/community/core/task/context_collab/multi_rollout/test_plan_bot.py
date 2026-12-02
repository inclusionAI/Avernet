import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    AdaptiveStageImprovementStrategy,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    CandidateScore,
    StrategyDescriptor,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_policy import (
    MultiRolloutLimits,
    MultiRolloutMethodPolicy,
    ParallelBestOf,
)
from agentclaw.community.core.task.context_collab.l5_methods.plan_bot_constants import (
    PLAN_SELECTION_REF,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.plan_bot import (
    ProductPlanBot,
    parse_plan_config,
    parse_stored_plan_config,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.session_messages import (
    OpenApiStageSessionMessages,
)
from tests.community.core.task.context_collab.multi_rollout.conftest import (
    STAGE,
    composition,
)
from tests.community.core.task.context_collab.product_profile_service.helpers import (
    persist_profile,
)


class Configs:
    def __init__(self, value):
        self.value = value

    def get_by_name(self, *, env, config_name):
        del env, config_name
        return self.value


class Identities:
    def resolve(self, candidate, context):
        del candidate, context
        return SimpleNamespace(
            bot_id="planner", owner_id="owner", lifecycle_stage="online"
        )


def plan_policy(count=3, concurrency=2):
    return MultiRolloutMethodPolicy(
        ParallelBestOf(count, concurrency, PLAN_SELECTION_REF),
        MultiRolloutLimits(
            max_rollouts=count,
            max_elapsed_seconds=3600,
            max_stage_dispatches=100,
            max_strategy_calls=8,
            max_no_progress=2,
        ),
        "per-candidate-workspace@1",
    )


def test_parse_plan_config_blank_disables_and_invalid_fails_closed():
    assert parse_plan_config('{"plan_bot_id": ""}') is None
    config = parse_plan_config(
        '{"plan_bot_id":"planner","multi_rollout":3,"max_concurrency":2}'
    )
    assert (config.plan_bot_id, config.rollouts, config.max_concurrency) == (
        "planner",
        3,
        2,
    )
    with pytest.raises(Invalid):
        parse_plan_config('{"plan_bot_id":"planner","multi_rollout":9}')
    with pytest.raises(Invalid):
        parse_plan_config('{"plan_bot_id":"planner","unknown":1}')
    inner = '{"plan_bot_id":"planner","multi_rollout":2}'
    assert parse_stored_plan_config(json.dumps(inner)).rollouts == 2
    assert parse_stored_plan_config(inner).rollouts == 2


@pytest.mark.asyncio
async def test_plan_bot_validates_batch_and_builds_candidate_texts():
    bot = SimpleNamespace(
        send_and_wait_async=AsyncMock(
            return_value={
                "status": "COMPLETED",
                "result": {
                    "content": (
                        '{"schema_version":"todo-plan@1","plans":['
                        '{"title":"方案A","content":"先做页面"},'
                        '{"title":"方案B","content":"先做接口"}]}'
                    )
                },
            }
        )
    )
    planner = ProductPlanBot(Configs(None), "pre", bot, Identities())
    planner._configs = Configs(
        SimpleNamespace(
            config_type="single_string",
            config_value=json.dumps('{"plan_bot_id":"planner","multi_rollout":2}'),
        )
    )
    plans = await planner.expand("需求", 2, SimpleNamespace())
    assert plans == (
        "方案标题：方案A\n方案内容：\n先做页面",
        "方案标题：方案B\n方案内容：\n先做接口",
    )
    with pytest.raises(Invalid):
        await planner.expand("需求", 3, SimpleNamespace())


@pytest.mark.asyncio
async def test_hosted_strategy_selects_plan_candidates_by_ordinal():
    strategy = AdaptiveStageImprovementStrategy(None, None, None, "pre", None)
    descriptor = strategy.require(plan_policy(), (), None)
    assert descriptor.reference == PLAN_SELECTION_REF
    scores = await strategy.evaluate(descriptor, None, (4, 5), None)
    assert scores == (
        CandidateScore(4, 1, "passed frozen trusted acceptance"),
        CandidateScore(5, 1, "passed frozen trusted acceptance"),
    )


@pytest.mark.asyncio
async def test_collet_creation_uses_distinct_plan_contents(multi):
    h = multi
    plans = (
        "方案标题：页面优先\n方案内容：\n先完成页面",
        "方案标题：接口优先\n方案内容：\n先完成接口",
        "方案标题：测试优先\n方案内容：\n先完成测试",
    )

    class Planner:
        async def expand(self, content, count, context):
            del content, context
            assert count == 3
            return plans

    h.strategy.require = lambda p, stages, context: StrategyDescriptor(
        PLAN_SELECTION_REF, "plan-bot/first-accepted@1", "trusted-evidence/v1", 0, 1
    )
    h.strategy.evaluate = AsyncMock(
        return_value=tuple(CandidateScore(i, 1, "accepted") for i in (1, 2, 3))
    )
    profile = persist_profile(h, "plan-profile", composition(plan_policy(3, 2)), STAGE)
    service = ProductProfileService(
        h.repository,
        h.authorization,
        h.execution,
        h.interaction,
        OpenApiStageSessionMessages(h.bot),
        h.controller,
        candidate_skills=h.candidate_skills,
        planner=Planner(),
    )
    collet = await service.create_product_collet(profile.id, "原始需求")
    snapshot = h.repository.get_collet(collet.id)
    assert [rollout.content for rollout in snapshot.rollouts] == list(plans)
    assert snapshot.multi is not None
    assert len(snapshot.multi.candidates) == 3


@pytest.mark.asyncio
async def test_plan_bot_failure_aborts_before_persisting_candidates(multi):
    h = multi

    class BrokenPlanner:
        async def expand(self, content, count, context):
            del content, count, context
            raise Invalid("plan Bot returned no plans")

    h.strategy.require = lambda p, stages, context: StrategyDescriptor(
        PLAN_SELECTION_REF, "plan-bot/first-accepted@1", "trusted-evidence/v1", 0, 1
    )
    profile = persist_profile(
        h, "plan-profile-failure", composition(plan_policy(2, 2)), STAGE
    )
    service = ProductProfileService(
        h.repository,
        h.authorization,
        h.execution,
        h.interaction,
        OpenApiStageSessionMessages(h.bot),
        h.controller,
        candidate_skills=h.candidate_skills,
        planner=BrokenPlanner(),
    )

    with pytest.raises(Invalid):
        await service.create_product_collet(profile.id, "原始需求")
