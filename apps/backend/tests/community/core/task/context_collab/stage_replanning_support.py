"""Shared replanning snapshots, provider doubles and decision builders."""

import json
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock, Mock


from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
)
from agentclaw.community.core.task.context_collab.l5_methods.replanning_conversation import (
    ReplanningConversation,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    AdaptiveStageImprovementStrategy,
    BotRepositoryRolloutIdentity,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CompiledStage,
    RuntimeSnapshot,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)


class MemoryConversations:
    def __init__(self):
        self.values = {}

    def reserve(self, collet_id, identity, request_digest, context):
        if collet_id not in self.values:
            self.values[collet_id] = ReplanningConversation(
                collet_id, identity, str(uuid4()), request_digest
            )
        value = self.values[collet_id]
        if value.identity != identity:
            from agentclaw.community.core.task.context_collab.errors import (
                ContextCollabVersionConflict,
            )

            raise ContextCollabVersionConflict("configured replanning Bot differs")
        return value

    def bind(self, conversation, session_id):
        self.values[conversation.collet_id] = replace(
            conversation, session_id=session_id
        )


def make_replanning():
    stages = [
        StageRollout(
            "design",
            14,
            S.ACCEPTANCE_SUCCEED,
            "bot",
            "worker",
            "完善设计",
            "session-design",
            [Artifact("text", "设计结果", ArtifactContentText("已确认设计"))],
            [AcceptanceResult("设计通过", True, "设计符合目标")],
            "",
        ),
        StageRollout(
            "build",
            15,
            S.ACCEPTANCE_FAILED,
            "bot",
            "worker",
            "补齐实现",
            "session-build",
            [],
            [AcceptanceResult("回归测试通过", False, "遗漏边界场景")],
            "验收未通过",
        ),
    ]
    snapshot = RuntimeSnapshot(
        collet=Collet(1, 2, "交付待办能力", S.ACCEPTANCE_FAILED),
        owner=PrincipalRef("human", "creator"),
        revision=1,
        current_rollout_id=3,
        rollouts=[
            ColletRollout(
                1, 3, stages, "交付待办能力（含历史修订）", S.ACCEPTANCE_FAILED
            )
        ],
        records=[],
        specs=(
            CompiledStage("design", (AgentRef("bot", "worker"),), (), ("设计通过",)),
            CompiledStage(
                "build", (AgentRef("bot", "worker"),), ("design",), ("回归测试通过",)
            ),
        ),
        bindings=(),
        relations=(),
        execution_ref="openapi-bot/v1",
        acceptance_ref="trusted-evidence/v1",
        overall_acceptance="stages",
    )
    configs = Mock(spec=TaskConfigRepositoryProtocol)
    configs.get_by_name.return_value = SimpleNamespace(
        config_type="single_string", config_value=json.dumps("todo-planner")
    )
    bots = Mock(spec=BotRepository)
    bots.classify_forum_recipient.return_value = ("live", "planner-owner")
    bot = SimpleNamespace(
        get_run=AsyncMock(),
        send_message=AsyncMock(
            return_value=BotSendResult("planning-run", "planning-session")
        ),
    )
    conversations = MemoryConversations()
    strategy = AdaptiveStageImprovementStrategy(
        bot, BotRepositoryRolloutIdentity(bots), configs, "pre", conversations
    )
    return SimpleNamespace(
        snapshot=snapshot,
        configs=configs,
        bots=bots,
        bot=bot,
        conversations=conversations,
        strategy=strategy,
        context=ActorContext(PrincipalRef("human", "creator"), "test"),
    )


def decision(action=A.OPTIMIZE):
    adjustment = {
        A.DO_NOTHING: "",
        A.OPTIMIZE: "补齐边界处理与回归用例后重新提交验收",
        A.RE_DO: "保持现有指令，因临时故障重新执行 build",
        A.SHUTDOWN: "按用户明确要求停止待办",
    }
    return {
        "schema_version": "todo-replan@1",
        "action": action.value,
        "reason": "依据用户反馈与真实验收结果判断",
        "adjustment": "保留设计并补齐边界场景" if action is not A.DO_NOTHING else "",
        "stages": [
            {"stage": "design", "action": "DO_NOTHING", "adjustment": ""},
            {
                "stage": "build",
                "action": action.value,
                "adjustment": adjustment[action],
            },
        ],
    }


def succeeded(h):
    current = h.snapshot.current()
    h.snapshot.rollouts[0] = replace(
        current,
        status=S.ACCEPTANCE_SUCCEED,
        stages=[
            replace(s, status=S.ACCEPTANCE_SUCCEED, acceptances=[], error_msg="")
            for s in current.stages
        ],
    )
    h.snapshot.collet = replace(h.snapshot.collet, status=S.ACCEPTANCE_SUCCEED)


async def propose(h, payload, feedback="请补齐边界场景"):
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {"content": json.dumps(payload)},
    }
    return await h.strategy.propose_adjustment(
        "stage-improvement-agent@1", h.snapshot, feedback, h.context
    )
