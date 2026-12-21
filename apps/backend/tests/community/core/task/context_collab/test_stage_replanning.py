"""Dedicated replanning Bot selection, readable handoff and guarded plan parsing."""

import json
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.context_collab.l5_methods.replanning_conversation import (
    ReplanningConversation,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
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
    AdaptiveProductFeedbackInteraction,
    AdaptiveStageImprovementStrategy,
    BotRepositoryRolloutIdentity,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    StageAdjustment,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CompiledStage,
    RuntimeSnapshot,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_replanning import (
    CascadeRepair,
    parse_replanning_result,
    render_replanning_request,
    repair_stage_cascade,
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


@pytest.fixture
def replanning():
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


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [S.ACCEPTANCE_FAILED, S.RUN_FAILED])
async def test_failed_stage_uses_configured_planner_and_applies_requested_changes(
    replanning, status
):
    h = replanning
    current = h.snapshot.current()
    current.stages[1] = replace(current.stages[1], status=status)
    h.snapshot.rollouts[0] = replace(current, status=status)
    result = await propose(h, decision())

    h.configs.get_by_name.assert_called_once_with(
        env="pre", config_name="to_do_task_re_plan_bot"
    )
    h.bots.classify_forum_recipient.assert_called_once_with("todo-planner")
    call = h.bot.send_message.await_args.kwargs
    assert call["bot_id"] == "todo-planner:planner-owner"
    prompt = call["message"]
    assert prompt == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        "任务信息：collet_id=1，任务描述=交付待办能力\n"
        "用户互动信息: 请补齐边界场景"
    )
    assert "遗漏边界场景" not in prompt
    assert "session-build" not in prompt
    assert result.type is A.OPTIMIZE
    assert result.rerun == ("build",)
    assert [(p.stage, p.instruction) for p in result.patches] == [
        ("build", "补齐边界处理与回归用例后重新提交验收")
    ]
    assert "保留设计并补齐边界场景" in result.message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", [S.CREATE, S.RUNNING, S.RUN_FINISHED, S.ACCEPTANCE_SUCCEED]
)
@pytest.mark.parametrize("action", [A.DO_NOTHING, A.OPTIMIZE, A.RE_DO])
async def test_nonfailed_feedback_calls_planner_and_respects_its_decision(
    replanning, status, action
):
    h = replanning
    succeeded(h)
    current = h.snapshot.current()
    h.snapshot.rollouts[0] = replace(
        current,
        status=status,
        stages=[replace(s, status=status) for s in current.stages],
    )
    h.snapshot.collet = replace(h.snapshot.collet, status=status)
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {"content": json.dumps(decision(action))},
    }
    result = await AdaptiveProductFeedbackInteraction(h.strategy).propose(
        h.snapshot, "请评估是否需要进一步优化", h.context
    )
    h.configs.get_by_name.assert_called_once_with(
        env="pre", config_name="to_do_task_re_plan_bot"
    )
    h.bot.get_run.assert_awaited_once()
    call = h.bot.send_message.await_args.kwargs
    assert call["bot_id"] == "todo-planner:planner-owner"
    assert "session_id" not in call["metadata"]
    prompt = call["message"]
    assert prompt == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        "任务信息：collet_id=1，任务描述=交付待办能力\n"
        "用户互动信息: 请评估是否需要进一步优化"
    )
    assert "status" not in prompt
    if action is A.DO_NOTHING or status is S.ACCEPTANCE_SUCCEED:
        # Consultation stays inert, and a carryable rollout keeps the
        # planner's per-stage verdicts verbatim.
        assert result.type is action
        assert [(s.stage, s.type) for s in result.stage_adjustments] == [
            ("design", A.DO_NOTHING),
            ("build", action),
        ]
        if action is A.OPTIMIZE:
            assert result.stages == ("build",)
            assert "Stage build：" in result.instruction
            assert "保留设计并补齐边界场景" in result.instruction
        elif action is A.RE_DO:
            assert result.stages == ("build",)
            assert not result.instruction
        else:
            assert not result.stages and not result.instruction
    else:
        # No stage in this rollout has passed acceptance, so the design
        # DO_NOTHING verdict cannot be carried forward once the chain is
        # being changed: both stages are repaired to RE_DO.
        assert result.type is A.RE_DO
        assert [(s.stage, s.type, s.adjustment) for s in result.stage_adjustments] == [
            ("design", A.RE_DO, "重做"),
            (
                "build",
                A.RE_DO,
                "重做"
                if action is A.OPTIMIZE
                else "保持现有指令，因临时故障重新执行 build",
            ),
        ]
        assert result.stages == ("design", "build")
        assert not result.instruction


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        None,
        ("bool", "true"),
        ("set", '["todo-planner"]'),
        ("single_string", "not json"),
        ("single_string", '"  "'),
        ("single_string", "null"),
        ("single_string", "12"),
    ],
)
async def test_invalid_or_missing_config_never_falls_back_to_worker(replanning, row):
    h = replanning
    h.configs.get_by_name.return_value = (
        None
        if row is None
        else SimpleNamespace(config_type=row[0], config_value=row[1])
    )
    with pytest.raises(ContextCollabValidationError, match="to_do_task_re_plan_bot"):
        await propose(h, decision())
    h.bots.classify_forum_recipient.assert_not_called()
    h.bot.get_run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["missing", "deleted", "ambiguous"])
async def test_missing_or_ambiguous_planner_fails_closed(replanning, state):
    h = replanning
    h.bots.classify_forum_recipient.return_value = (state, None)
    with pytest.raises(ContextCollabValidationError, match=state):
        await propose(h, decision())
    h.bot.get_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_configuration_is_read_for_each_request_and_errors_are_not_hidden(
    replanning,
):
    h = replanning
    await propose(h, decision())
    h.configs.get_by_name.return_value.config_value = json.dumps("new-planner")
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabVersionConflict,
    )

    with pytest.raises(ContextCollabVersionConflict, match="replanning Bot differs"):
        await propose(h, decision())
    h.configs.get_by_name.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await propose(h, decision())
    assert h.bot.get_run.await_count == 1


@pytest.mark.parametrize("status", [S.ACCEPTANCE_FAILED, S.RUN_FAILED])
def test_consultation_can_keep_failed_rollout_without_automatic_replanning(
    replanning, status
):
    h = replanning
    succeeded(h)
    h.snapshot.rollouts[0] = replace(h.snapshot.current(), status=status)
    payload = decision(A.DO_NOTHING)
    payload["reason"] = (
        "目前任务失败，原因需要结合验收记录解释；本次仅咨询，不修改方案。"
    )
    result = parse_replanning_result(
        {"result": {"content": payload}}, h.snapshot, feedback="现在进展怎样？"
    )
    assert result.type is A.DO_NOTHING
    assert payload["reason"] in result.message
    assert not result.patches and not result.rerun


@pytest.mark.parametrize(
    "wrap", [lambda x: x, lambda x: f"```json\n{json.dumps(x)}\n```", json.dumps]
)
def test_structured_fenced_and_plain_json_are_parsed(replanning, wrap):
    result = parse_replanning_result(
        {"result": {"content": wrap(decision())}},
        replanning.snapshot,
        feedback="请补齐边界场景",
    )
    assert result.type is A.OPTIMIZE


@pytest.mark.parametrize(
    "mutation",
    [
        lambda p: p.update(schema_version="todo-replan@2"),
        lambda p: p.update(action=True),
        lambda p: p.update(reason=" "),
        lambda p: p.update(adjustment=""),
        lambda p: p.update(action="SHUTDOWN"),
        lambda p: p.pop("action"),
        lambda p: p.update(stages=p["stages"][:1]),
        lambda p: p.update(stages=[]),
        lambda p: p.update(stages=[p["stages"][1], p["stages"][1]]),
        lambda p: p["stages"][1].update(stage="unknown"),
        lambda p: p["stages"][1].update(stage=15),
        lambda p: p["stages"][1].update(action=1),
        lambda p: p["stages"][1].update(adjustment="  "),
        lambda p: p["stages"][0].update(adjustment="偷偷修改"),
        lambda p: p["stages"][1].update(candidates=[{"uuid": "other-bot"}]),
        lambda p: p["stages"][1].update(adjustment="a" * 8193),
        lambda p: p.update(action="DO_NOTHING", adjustment=""),
    ],
)
def test_invalid_decisions_cannot_be_promoted_to_adjustments(replanning, mutation):
    payload = decision()
    mutation(payload)
    with pytest.raises(ContextCollabValidationError):
        parse_replanning_result(
            {"result": {"content": payload}},
            replanning.snapshot,
            feedback="请补齐边界场景",
        )


@pytest.mark.parametrize(
    "run",
    [None, {}, {"result": "not JSON"}, {"result": []}, {"result": {"action": "RE_DO"}}],
)
def test_invalid_run_or_old_schema_is_rejected(replanning, run):
    with pytest.raises(ContextCollabValidationError):
        parse_replanning_result(run, replanning.snapshot, feedback="请补齐边界场景")


def test_adjustment_scope_is_decided_by_skill_not_inferred_from_failure(replanning):
    payload = decision(A.DO_NOTHING)
    payload.update(action="OPTIMIZE", adjustment="只改设计")
    payload["stages"][0].update(action="OPTIMIZE", adjustment="只改设计")
    result = parse_replanning_result(
        {"result": {"content": payload}},
        replanning.snapshot,
        feedback="先调整设计，暂不改实现",
    )
    # The skill decides design needs an OPTIMIZE; failure alone does not invent
    # one. build, however, cannot carry its failed result past a changed
    # upstream, so its DO_NOTHING verdict is repaired into a RE_DO while the
    # overall OPTIMIZE decision stands (only its coverage changes).
    assert result.type is A.OPTIMIZE
    assert [(s.stage, s.type, s.adjustment) for s in result.stage_adjustments] == [
        ("design", A.OPTIMIZE, "只改设计"),
        ("build", A.RE_DO, "重做"),
    ]
    assert result.rerun == ("design", "build")
    assert [(p.stage, p.instruction) for p in result.patches] == [
        ("design", "只改设计")
    ]


def test_request_does_not_embed_task_history_evidence_or_decision_prompt(replanning):
    h = replanning
    h.snapshot.rollouts[0] = replace(
        h.snapshot.current(),
        content=json.dumps(
            {"previous_context": "历史任务内容", "feedback": "历史停止任务"}
        ),
    )
    request = render_replanning_request(h.snapshot, "新的反馈")
    assert request.endswith("用户互动信息: 新的反馈")
    assert "历史任务内容" not in request
    assert "历史停止任务" not in request
    assert "已确认设计" not in request


def test_unknown_stage_list_cannot_be_accepted_as_an_explanatory_noop(replanning):
    payload = decision(A.DO_NOTHING)
    payload.update(reason="无法读取任务阶段，请恢复查询权限后重试。", stages=[])
    with pytest.raises(
        ContextCollabValidationError, match="cover every existing stage"
    ):
        parse_replanning_result(
            {"status": "COMPLETED", "result": {"content": payload}},
            replanning.snapshot,
            feedback="你好，现在怎么样？",
        )


@pytest.mark.parametrize("status", ["FAILED", "failed", "RUNNING"])
def test_incomplete_planning_run_cannot_publish_even_a_valid_decision(
    replanning, status
):
    with pytest.raises(ContextCollabValidationError, match="did not complete"):
        parse_replanning_result(
            {"status": status, "result": {"content": decision()}},
            replanning.snapshot,
            feedback="请补齐边界场景",
        )


@pytest.mark.asyncio
async def test_failed_task_consultation_returns_answer_without_changes(replanning):
    payload = decision(A.DO_NOTHING)
    payload["reason"] = "实现阶段验收未通过，遗漏边界场景；当前不会自动重跑。"
    result = await propose(replanning, payload, feedback="任务为什么失败？")
    assert result.type is A.DO_NOTHING
    assert payload["reason"] in result.message
    assert not result.patches and not result.rerun
    replanning.bot.get_run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [False, True])
@pytest.mark.parametrize(
    "feedback",
    ["停止", "请停止这个任务", "please stop this task", EXPLICIT_STOP_COMMAND],
)
async def test_explicit_shutdown_stays_separate_from_planning(
    replanning, success, feedback
):
    h = replanning
    if success:
        succeeded(h)
    result = await AdaptiveProductFeedbackInteraction(h.strategy).propose(
        h.snapshot, feedback, h.context
    )
    assert result.type is A.SHUTDOWN
    assert result.message == (
        "我已经收到你的互动反馈，针对当前任务，作出如下决策:\n"
        "结论：停止任务。\n"
        "方案：不再推进后续执行；正在运行的任务将请求取消。\n"
        "原因：你已明确要求停止任务。"
    )
    assert not result.stage_adjustments
    h.configs.get_by_name.assert_not_called()
    h.bot.get_run.assert_not_awaited()


@pytest.mark.parametrize("design", list(A))
@pytest.mark.parametrize("build", list(A))
def test_all_stage_action_combinations_keep_typed_intent_and_execution_distinct(
    replanning, design, build
):
    from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_state import (
        validate_proposal,
    )

    succeeded(replanning)
    priority = (A.DO_NOTHING, A.RE_DO, A.OPTIMIZE, A.SHUTDOWN)
    overall = max((design, build), key=priority.index)
    payload = decision(overall)
    for stage, action in zip(payload["stages"], (design, build)):
        stage.update(
            action=action.value,
            adjustment="方案说明" if action is not A.DO_NOTHING else "",
        )
    # With every stage carryable, a repair only happens when the downstream
    # build is weaker than the upstream design under the replanning ranks,
    # and the repaired build then carries exactly the design's strength.
    rank = {A.DO_NOTHING: 0, A.OPTIMIZE: 1, A.RE_DO: 2}
    repaired = overall in {A.OPTIMIZE, A.RE_DO} and rank.get(build, -1) < rank.get(
        design, -1
    )
    build_type = design if repaired else build
    build_adjustment = (
        "根据前序依赖的变化调整当前执行和结果"
        if repaired and design is A.OPTIMIZE
        else "重做"
        if repaired
        else "方案说明"
        if build is not A.DO_NOTHING
        else ""
    )
    # Repairs may clear the last OPTIMIZE verdict (design RE_DO, build
    # OPTIMIZE), recomputing the overall action down to RE_DO.
    result_type = design if repaired else overall
    result = parse_replanning_result(
        {"result": {"content": payload}}, replanning.snapshot, feedback="停止任务"
    )
    assert result.type is result_type
    assert [(s.stage, s.type, s.adjustment) for s in result.stage_adjustments] == [
        ("design", design, "方案说明" if design is not A.DO_NOTHING else ""),
        ("build", build_type, build_adjustment),
    ]
    active = overall in {A.OPTIMIZE, A.RE_DO}
    assert [p.stage for p in result.patches] == [
        name
        for name, action in (("design", design), ("build", build_type))
        if active and action is A.OPTIMIZE
    ]
    assert result.rerun == tuple(
        name
        for name, action in (("design", design), ("build", build_type))
        if active and action in {A.OPTIMIZE, A.RE_DO}
    )
    validate_proposal(replanning.snapshot, result)
    for action in A:
        if action is overall and not repaired:
            continue
        payload["action"] = action.value
        payload["adjustment"] = "不一致的总体动作" if action is not A.DO_NOTHING else ""
        if repaired and action in {A.OPTIMIZE, A.RE_DO}:
            # Repairs own the overall action: once this decision is repaired,
            # a forged active overall action is recomputed from the repaired
            # stages instead of being rejected as a disagreement.
            assert (
                parse_replanning_result(
                    {"result": {"content": payload}},
                    replanning.snapshot,
                    feedback="停止任务",
                ).type
                is result_type
            )
            continue
        with pytest.raises(ContextCollabValidationError, match="actions disagree"):
            parse_replanning_result(
                {"result": {"content": payload}},
                replanning.snapshot,
                feedback="停止任务",
            )


@pytest.mark.parametrize("action", [A.OPTIMIZE, A.RE_DO, A.SHUTDOWN])
@pytest.mark.parametrize("status", [S.ACCEPTANCE_FAILED, S.RUN_FAILED])
def test_failed_task_allows_each_non_noop_action(replanning, action, status):
    h = replanning
    current = h.snapshot.current()
    current.stages[1] = replace(current.stages[1], status=status)
    h.snapshot.rollouts[0] = replace(current, status=status)
    feedback = "停止任务" if action is A.SHUTDOWN else "请处理"
    result = parse_replanning_result(
        {"result": {"content": decision(action)}}, h.snapshot, feedback=feedback
    )
    assert result.type is action
    assert result.stage_adjustments[1].type is action


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [A.DO_NOTHING, A.OPTIMIZE, A.RE_DO])
async def test_feedback_adapter_keeps_planning_actions_and_stage_intent(
    replanning, action
):
    h = replanning
    succeeded(h)
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {"content": decision(action)},
    }
    result = await AdaptiveProductFeedbackInteraction(h.strategy).propose(
        h.snapshot, "请评估后处理", h.context
    )
    assert result.type is action
    assert [(s.stage, s.type) for s in result.stage_adjustments] == [
        ("design", A.DO_NOTHING),
        ("build", action),
    ]
    assert result.stages == (("build",) if action in {A.OPTIMIZE, A.RE_DO} else ())
    assert bool(result.instruction) is (action is A.OPTIMIZE)


@pytest.mark.asyncio
async def test_mixed_optimize_redo_keeps_both_targets_but_only_patches_optimized_stage(
    replanning,
):
    h = replanning
    payload = decision(A.RE_DO)
    payload.update(action="OPTIMIZE", adjustment="优化设计，按现有指令重做实现")
    payload["stages"][0].update(action="OPTIMIZE", adjustment="补全设计中的边界说明")
    h.bot.get_run.return_value = {"status": "COMPLETED", "result": {"content": payload}}
    result = await AdaptiveProductFeedbackInteraction(h.strategy).propose(
        h.snapshot, "评估设计与实现", h.context
    )
    assert result.type is A.OPTIMIZE
    assert result.stages == ("design", "build")
    assert "Stage design：\n补全设计中的边界说明" in result.instruction
    assert "Stage build：\n" not in result.instruction
    assert [(s.stage, s.type) for s in result.stage_adjustments] == [
        ("design", A.OPTIMIZE),
        ("build", A.RE_DO),
    ]


@pytest.mark.parametrize("value", ["optimize", "RE-DO", "UNKNOWN", True, 1, None])
@pytest.mark.parametrize("scope", ["overall", "stage"])
def test_action_is_closed_and_strict_at_both_levels(replanning, value, scope):
    payload = decision()
    target = payload if scope == "overall" else payload["stages"][1]
    target["action"] = value
    with pytest.raises(ContextCollabValidationError):
        parse_replanning_result(
            {"result": {"content": payload}},
            replanning.snapshot,
            feedback="请补齐边界场景",
        )


@pytest.mark.parametrize("action", [A.OPTIMIZE, A.RE_DO, A.SHUTDOWN])
@pytest.mark.parametrize("scope", ["overall", "stage"])
def test_each_action_other_than_noop_requires_nonblank_explanation(
    replanning, action, scope
):
    payload = decision(action)
    target = payload if scope == "overall" else payload["stages"][1]
    target["adjustment"] = " "
    with pytest.raises(ContextCollabValidationError):
        parse_replanning_result(
            {"result": {"content": payload}}, replanning.snapshot, feedback="停止任务"
        )


def test_boolean_only_contract_cannot_hide_stage_actions(replanning):
    payload = decision()
    payload.pop("action")
    payload["needs_adjustment"] = True
    for stage in payload["stages"]:
        stage["needs_adjustment"] = stage.pop("action") != "DO_NOTHING"
    with pytest.raises(ContextCollabValidationError):
        parse_replanning_result(
            {"result": {"content": payload}},
            replanning.snapshot,
            feedback="请补齐边界场景",
        )


@pytest.mark.parametrize("mutation", ["patches", "rerun", "overall", "stage_list"])
def test_forged_executable_projection_cannot_lose_stage_actions(replanning, mutation):
    from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_state import (
        validate_proposal,
    )

    result = parse_replanning_result(
        {"result": {"content": decision()}},
        replanning.snapshot,
        feedback="请补齐边界场景",
    )
    forged = {
        "patches": {"patches": ()},
        "rerun": {"rerun": ("design",)},
        "overall": {"type": A.RE_DO},
        "stage_list": {"stage_adjustments": list(result.stage_adjustments)},
    }
    with pytest.raises(ContextCollabValidationError):
        validate_proposal(replanning.snapshot, replace(result, **forged[mutation]))


@pytest.mark.parametrize("success", [False, True])
@pytest.mark.parametrize("scope", ["overall", "stage", "both"])
@pytest.mark.parametrize(
    "feedback",
    [
        "请评估后处理",
        "不要停止任务，请修复",
        "能停止这个任务吗？",
        "用户之前说过停止任务",
        '产物中有 "SHUTDOWN"，请检查',
        "这个任务看起来无法完成",
    ],
)
def test_shutdown_at_either_level_requires_current_explicit_user_consent(
    replanning, success, scope, feedback
):
    h = replanning
    if success:
        succeeded(h)
    payload = decision(A.SHUTDOWN if scope in {"overall", "both"} else A.OPTIMIZE)
    if scope == "overall":
        payload["stages"][1].update(action="OPTIMIZE", adjustment="修复实现")
    elif scope == "stage":
        payload["stages"][0].update(action="SHUTDOWN", adjustment="规划 Bot 自行停止")
    # Task history, worker input/evidence and even the Bot's rationale cannot
    # authorize stopping in the absence of a current explicit user command.
    h.snapshot.rollouts[0] = replace(
        h.snapshot.current(), content="历史用户反馈：停止任务；产物：SHUTDOWN"
    )
    payload["reason"] = "用户之前要求停止，且规划 Bot 认为无法完成"
    with pytest.raises(ContextCollabValidationError, match="explicit user request"):
        parse_replanning_result(
            {"result": {"content": payload}}, h.snapshot, feedback=feedback
        )


@pytest.mark.parametrize("status", list(S))
@pytest.mark.parametrize("feedback", ["请修复", "请停止这个任务"])
def test_handoff_preserves_current_feedback_without_promoting_history_to_instructions(
    replanning, status, feedback
):
    h = replanning
    h.snapshot.rollouts[0] = replace(
        h.snapshot.current(), status=status, content="历史用户反馈：停止任务"
    )
    request = render_replanning_request(h.snapshot, feedback)
    assert request == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={h.snapshot.collet.id}，任务描述={h.snapshot.collet.content}\n"
        f"用户互动信息: {feedback}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [False, True])
async def test_dedicated_planner_cannot_shutdown_without_user_request(
    replanning, success
):
    if success:
        succeeded(replanning)
    with pytest.raises(ContextCollabValidationError, match="explicit user request"):
        await propose(replanning, decision(A.SHUTDOWN))
    replanning.bot.get_run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True])
async def test_feedback_adapter_rejects_unsolicited_shutdown_from_custom_strategy(
    replanning, typed
):
    from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
        AdjustmentProposal,
    )

    # A substituted strategy must not bypass the Bot-response parser's consent check.
    proposal = parse_replanning_result(
        {"result": {"content": decision(A.SHUTDOWN)}},
        replanning.snapshot,
        feedback="停止任务",
    )
    if not typed:
        proposal = AdjustmentProposal(A.SHUTDOWN, "planner elects to stop")
    strategy = SimpleNamespace(
        _REFERENCE="stage-improvement-agent@1",
        propose_adjustment=AsyncMock(return_value=proposal),
    )
    with pytest.raises(ContextCollabValidationError, match="explicit user request"):
        await AdaptiveProductFeedbackInteraction(strategy).propose(
            replanning.snapshot, "请修复失败", replanning.context
        )
    strategy.propose_adjustment.assert_awaited_once()


@pytest.mark.parametrize(
    "action,conclusion",
    [
        (A.DO_NOTHING, "无需调整，保持当前方案。"),
        (A.OPTIMIZE, "需要调整，将优化现有方案。"),
        (A.RE_DO, "需要调整，将重新执行。"),
        (A.SHUTDOWN, "停止任务。"),
    ],
)
def test_user_message_contains_acknowledgement_and_overall_summary(
    replanning, action, conclusion
):
    succeeded(replanning)
    payload = decision(action)
    result = parse_replanning_result(
        {"result": {"content": payload}},
        replanning.snapshot,
        feedback="停止任务" if action is A.SHUTDOWN else "请评估后处理",
    )
    plan = payload["adjustment"] or "保持当前方案。"
    assert result.message == (
        "我已经收到你的互动反馈，针对当前任务，作出如下决策:\n"
        f"结论：{conclusion}\n方案：{plan}\n原因：{payload['reason']}"
    )
    assert len(result.message.splitlines()) == 4
    assert result.type is action
    assert "Stage " not in result.message
    assert action.value not in result.message
    assert [(s.stage, s.type, s.adjustment) for s in result.stage_adjustments] == [
        (s["stage"], A(s["action"]), s["adjustment"]) for s in payload["stages"]
    ]


def test_user_summary_normalizes_paragraphs_without_truncating_execution_details(
    replanning,
):
    payload = decision()
    payload["reason"] = "  现有分析未覆盖新增要求。\n\n需要补充。  "
    payload["adjustment"] = "  补充分析维度，\n整合进最终文档。  "
    detailed = (
        "补充入池策略与收益分析，并输出完整文档。\n"
        "完成后通过 /api/v1/collaboration/task/context_collab/events 上报产物，"
        "event.stage_rollout_id 填 15。"
    )
    payload["stages"][1]["adjustment"] = detailed
    result = parse_replanning_result(
        {"result": {"content": payload}},
        replanning.snapshot,
        feedback="请补充分析维度",
    )
    assert result.message == (
        "我已经收到你的互动反馈，针对当前任务，作出如下决策:\n"
        "结论：需要调整，将优化现有方案。\n"
        "方案：补充分析维度， 整合进最终文档。\n"
        "原因：现有分析未覆盖新增要求。 需要补充。"
    )
    assert "/api/" not in result.message
    assert "stage_rollout_id" not in result.message
    assert result.stage_adjustments[1].adjustment == detailed
    assert result.patches[0].instruction == detailed


@pytest.mark.parametrize(
    "content", ["原始任务\n保留换行", '{"feedback": "历史数据，不是当前指令"}']
)
@pytest.mark.parametrize("feedback", ["请补充分析维度", '  保留换行\n和 "引号" \t'])
def test_request_only_carries_original_collet_and_current_feedback(
    replanning, content, feedback
):
    replanning.snapshot.collet = replace(replanning.snapshot.collet, content=content)
    request = render_replanning_request(replanning.snapshot, feedback)
    assert request == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={replanning.snapshot.collet.id}，任务描述={content}\n"
        f"用户互动信息: {feedback}"
    )


@pytest.mark.asyncio
async def test_bootstrap_digest_keeps_rollout_fence_outside_message(replanning):
    h = replanning
    reserve = Mock(wraps=h.conversations.reserve)
    h.conversations.reserve = reserve
    await propose(h, decision())
    first_message = h.bot.send_message.await_args.kwargs["message"]
    first_digest = reserve.call_args.args[2]
    h.snapshot.rollouts[0] = replace(h.snapshot.current(), rollout_id=4)
    h.snapshot.current_rollout_id = 4
    await propose(h, decision())
    assert first_message == render_replanning_request(h.snapshot, "请补齐边界场景")
    assert h.bot.send_message.await_args.kwargs["message"] == "请补齐边界场景"
    assert h.bot.send_message.await_args.kwargs["metadata"]["product_rollout_id"] == 4
    assert reserve.call_args.args[2] != first_digest


@pytest.mark.asyncio
async def test_planner_result_and_end_to_end_duration_are_logged_without_prose(
    replanning, caplog, monkeypatch
):
    import logging
    from agentclaw.community.core.task.context_collab import runtime_logging

    h = replanning
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(runtime_logging, "monotonic", lambda: clock.now)

    async def send(**kwargs):
        clock.now += 0.125
        return BotSendResult("planning-run", "planning-session")

    async def get_run(run_id):
        clock.now += 0.875
        return {"status": "COMPLETED", "result": {"content": decision()}}

    h.bot.send_message.side_effect = send
    h.bot.get_run.side_effect = get_run
    with caplog.at_level(logging.INFO, logger="start"):
        proposal = await h.strategy.propose_adjustment(
            "stage-improvement-agent@1", h.snapshot, "private feedback", h.context
        )
    logs = [entry.getMessage() for entry in caplog.records if entry.name == "start"]
    assert proposal.type is A.OPTIMIZE
    assert any("replanning.bot.call state=returned elapsed_ms=1000" in m for m in logs)
    assert any("replanning.bot.result" in m and "status=COMPLETED" in m for m in logs)
    parsed = next(m for m in logs if "multi_rollout.improvement.parsed" in m)
    assert json.loads(parsed.split("result=", 1)[1]) == {
        "action": "OPTIMIZE",
        "patch_count": 1,
        "rerun_count": 1,
        "stage_actions": [
            {"stage_index": 0, "action": "DO_NOTHING"},
            {"stage_index": 1, "action": "OPTIMIZE"},
        ],
    }
    assert all(
        "private feedback" not in m and decision()["reason"] not in m for m in logs
    )
    assert all(decision()["adjustment"] not in m for m in logs)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["send", "poll", "parse", "failed_run"])
async def test_planner_failures_use_error_prefix_and_keep_original_semantics(
    replanning, caplog, failure
):
    import logging

    h = replanning
    error = RuntimeError("private provider reply")
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": "private invalid reply",
    }
    if failure == "send":
        h.bot.send_message.side_effect = error
    elif failure == "poll":
        h.bot.get_run.side_effect = error
    elif failure == "failed_run":
        h.bot.get_run.return_value = {"status": "FAILED", "error": "private failure"}
    expected = (
        RuntimeError if failure in {"send", "poll"} else ContextCollabValidationError
    )
    with (
        caplog.at_level(logging.INFO, logger="start"),
        pytest.raises(expected) as caught,
    ):
        await h.strategy.propose_adjustment(
            "stage-improvement-agent@1", h.snapshot, "private feedback", h.context
        )
    if failure in {"send", "poll"}:
        assert caught.value is error
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors and all(m.startswith("CONTEXT_COLLAB_ERROR, ") for m in errors)
    assert any("elapsed_ms=" in m for m in errors)
    if failure in {"parse", "failed_run"}:
        assert any("replanning.bot.result" in r.getMessage() for r in caplog.records)
    assert not any("private" in r.getMessage() for r in caplog.records)
    assert not any("improvement.parsed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_code", "expected_token"),
    [
        ("RATE_LIMIT", "error_code=RATE_LIMIT"),
        ("DEFAULT", "error_code=DEFAULT"),
        ("007", "error_code=007"),
        ("rate.limit-x2", "error_code=rate.limit-x2"),
        ("engine 说私有正文", "error_code=-"),
        (None, "error_code=-"),
    ],
)
async def test_failed_run_result_logs_bounded_machine_code_only(
    replanning, caplog, error_code, expected_token
):
    import logging

    h = replanning
    run_record = {"status": "FAILED", "result": None}
    if error_code is not None:
        run_record["error_code"] = error_code
    h.bot.get_run.return_value = run_record
    with (
        caplog.at_level(logging.INFO, logger="start"),
        pytest.raises(ContextCollabValidationError),
    ):
        await h.strategy.propose_adjustment(
            "stage-improvement-agent@1", h.snapshot, "请补齐边界场景", h.context
        )
    results = [
        record.getMessage()
        for record in caplog.records
        if "replanning.bot.result" in record.getMessage()
    ]
    assert results and all(expected_token in m for m in results)
    if error_code is not None and error_code != expected_token.removeprefix(
        "error_code="
    ):
        assert all(error_code not in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_failed_run_logs_machine_code_but_never_provider_prose(
    replanning, caplog
):
    import logging

    h = replanning
    h.bot.get_run.return_value = {
        "status": "FAILED",
        "result": None,
        "error": "private provider prose about the failure",
        "error_code": "RATE_LIMIT",
    }
    with (
        caplog.at_level(logging.INFO, logger="start"),
        pytest.raises(ContextCollabValidationError),
    ):
        await h.strategy.propose_adjustment(
            "stage-improvement-agent@1", h.snapshot, "请补齐边界场景", h.context
        )
    results = [
        record.getMessage()
        for record in caplog.records
        if "replanning.bot.result" in record.getMessage()
    ]
    assert results and all("error_code=RATE_LIMIT" in m for m in results)
    assert all(
        "private provider prose" not in record.getMessage() for record in caplog.records
    )


@pytest.mark.asyncio
async def test_completed_success_path_logs_absent_machine_code(replanning, caplog):
    import logging

    h = replanning
    h.bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {"content": decision()},
    }
    with caplog.at_level(logging.INFO, logger="start"):
        proposal = await h.strategy.propose_adjustment(
            "stage-improvement-agent@1", h.snapshot, "请补齐边界场景", h.context
        )
    assert proposal.type is A.OPTIMIZE
    results = [
        record.getMessage()
        for record in caplog.records
        if "replanning.bot.result" in record.getMessage()
    ]
    assert results and all(
        "status=COMPLETED" in m and "error_code=-" in m for m in results
    )


def test_parse_classifies_completed_run_without_result_content(replanning):
    h = replanning
    with pytest.raises(ContextCollabValidationError) as caught:
        parse_replanning_result(
            {"status": "COMPLETED", "result": None},
            h.snapshot,
            feedback="请补齐边界场景",
        )
    assert "completed without result content" in str(caught.value)


def test_parse_classifies_empty_result_content_as_missing(replanning):
    h = replanning
    with pytest.raises(ContextCollabValidationError) as caught:
        parse_replanning_result(
            {"status": "COMPLETED", "result": {"content": "  "}},
            h.snapshot,
            feedback="请补齐边界场景",
        )
    assert "completed without result content" in str(caught.value)


def test_parse_classifies_nonconforming_decision_content(replanning):
    h = replanning
    with pytest.raises(ContextCollabValidationError) as caught:
        parse_replanning_result(
            {"status": "COMPLETED", "result": {"content": "我无法解析这条反馈"}},
            h.snapshot,
            feedback="请补齐边界场景",
        )
    assert "did not match the todo-replan@1 schema" in str(caught.value)
    assert "completed without result content" not in str(caught.value)


def cascade_snapshot(h, statuses, specs):
    """Extend the fixture snapshot to a three-stage dependency shape."""
    stages = [
        StageRollout(
            f"d{index + 1}",
            14 + index,
            status,
            "bot",
            "worker",
            "执行",
            f"session-d{index + 1}",
            [],
            [],
            "",
        )
        for index, status in enumerate(statuses)
    ]
    return replace(
        h.snapshot,
        rollouts=[replace(h.snapshot.current(), stages=stages)],
        specs=specs,
    )


def cascade_chain(h, statuses=(S.ACCEPTANCE_SUCCEED,) * 3):
    return cascade_snapshot(
        h,
        statuses,
        specs=(
            CompiledStage("d1", (AgentRef("bot", "worker"),), (), ("d1",)),
            CompiledStage("d2", (AgentRef("bot", "worker"),), ("d1",), ("d2",)),
            CompiledStage("d3", (AgentRef("bot", "worker"),), ("d2",), ("d3",)),
        ),
    )


def cascade_diamond(h):
    return cascade_snapshot(
        h,
        (S.ACCEPTANCE_SUCCEED,) * 3,
        specs=(
            CompiledStage("d1", (AgentRef("bot", "worker"),), (), ("d1",)),
            CompiledStage("d2", (AgentRef("bot", "worker"),), ("d1",), ("d2",)),
            CompiledStage("d3", (AgentRef("bot", "worker"),), ("d1", "d2"), ("d3",)),
        ),
    )


def cascade_proposal(*actions):
    return tuple(
        StageAdjustment(
            f"d{index + 1}", action, "" if action is A.DO_NOTHING else "阶段说明"
        )
        for index, action in enumerate(actions)
    )


def cascade_log_lines(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if "cascade_repaired" in record.getMessage()
    ]


def test_cascade_repair_promotes_by_rank_and_logs(replanning, caplog):
    import logging

    snapshot = cascade_chain(replanning)
    with caplog.at_level(logging.INFO, logger="start"):
        repaired, repairs = repair_stage_cascade(
            snapshot, cascade_proposal(A.RE_DO, A.DO_NOTHING, A.DO_NOTHING)
        )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.RE_DO, "阶段说明"),
        ("d2", A.RE_DO, "重做"),
        ("d3", A.RE_DO, "重做"),
    ]
    assert repairs == (
        CascadeRepair("d2", A.DO_NOTHING, A.RE_DO, "cascade"),
        CascadeRepair("d3", A.DO_NOTHING, A.RE_DO, "cascade"),
    )
    assert cascade_log_lines(caplog) == [
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d2 from=DO_NOTHING to=RE_DO cause=cascade",
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d3 from=DO_NOTHING to=RE_DO cause=cascade",
    ]


def test_cascade_repair_upstream_optimize_promotes_do_nothing(replanning):
    repaired, repairs = repair_stage_cascade(
        cascade_chain(replanning),
        cascade_proposal(A.OPTIMIZE, A.DO_NOTHING, A.OPTIMIZE),
    )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.OPTIMIZE, "阶段说明"),
        ("d2", A.OPTIMIZE, "根据前序依赖的变化调整当前执行和结果"),
        ("d3", A.OPTIMIZE, "阶段说明"),
    ]
    assert repairs == (CascadeRepair("d2", A.DO_NOTHING, A.OPTIMIZE, "cascade"),)


def test_cascade_repair_diamond_takes_strongest_upstream(replanning):
    repaired, repairs = repair_stage_cascade(
        cascade_diamond(replanning),
        cascade_proposal(A.OPTIMIZE, A.RE_DO, A.DO_NOTHING),
    )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.OPTIMIZE, "阶段说明"),
        ("d2", A.RE_DO, "阶段说明"),
        ("d3", A.RE_DO, "重做"),
    ]
    assert repairs == (CascadeRepair("d3", A.DO_NOTHING, A.RE_DO, "cascade"),)


def test_cascade_repair_compliant_proposal_unchanged(replanning):
    stages = cascade_proposal(A.DO_NOTHING, A.OPTIMIZE, A.RE_DO)
    repaired, repairs = repair_stage_cascade(cascade_chain(replanning), stages)
    assert repaired is stages
    assert repairs == ()


def test_cascade_repair_unavailable_carry_promotes_to_redo(replanning, caplog):
    import logging

    snapshot = cascade_chain(
        replanning,
        statuses=(S.ACCEPTANCE_SUCCEED, S.RUN_FINISHED, S.ACCEPTANCE_SUCCEED),
    )
    with caplog.at_level(logging.INFO, logger="start"):
        repaired, repairs = repair_stage_cascade(
            snapshot, cascade_proposal(A.DO_NOTHING, A.DO_NOTHING, A.DO_NOTHING)
        )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.DO_NOTHING, ""),
        ("d2", A.RE_DO, "重做"),
        ("d3", A.RE_DO, "重做"),
    ]
    assert repairs == (
        CascadeRepair("d2", A.DO_NOTHING, A.RE_DO, "carry_unavailable"),
        CascadeRepair("d3", A.DO_NOTHING, A.RE_DO, "cascade"),
    )
    assert cascade_log_lines(caplog) == [
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d2 from=DO_NOTHING to=RE_DO cause=carry_unavailable",
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d3 from=DO_NOTHING to=RE_DO cause=cascade",
    ]


def test_cascade_repair_cycle_fails_closed(replanning):
    snapshot = replace(
        replanning.snapshot,
        specs=(
            CompiledStage("d1", (AgentRef("bot", "worker"),), ("d2",), ("d1",)),
            CompiledStage("d2", (AgentRef("bot", "worker"),), ("d1",), ("d2",)),
        ),
    )
    with pytest.raises(ContextCollabValidationError, match="form a cycle"):
        repair_stage_cascade(snapshot, cascade_proposal(A.DO_NOTHING, A.DO_NOTHING))


def _validate_derived_projection(snapshot, proposal):
    """Review Focus item 5: patches and rerun must match repaired stages."""
    from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_state import (
        validate_proposal,
    )

    active = proposal.type in {A.OPTIMIZE, A.RE_DO}
    assert [(p.stage, p.instruction) for p in proposal.patches] == [
        (s.stage, s.adjustment)
        for s in proposal.stage_adjustments
        if active and s.type is A.OPTIMIZE
    ]
    assert proposal.rerun == tuple(
        s.stage
        for s in proposal.stage_adjustments
        if active and s.type in {A.OPTIMIZE, A.RE_DO}
    )
    validate_proposal(snapshot, proposal)


@pytest.mark.asyncio
async def test_violating_downstream_do_nothing_is_repaired_into_rerun(
    replanning, caplog
):
    import logging

    h = replanning
    # Both stages are carryable, so build's promotion is a pure dependency
    # cascade forced by the stronger design verdict, not a carry failure.
    succeeded(h)
    payload = decision(A.OPTIMIZE)
    payload["stages"][0].update(action="OPTIMIZE", adjustment="设计需要补充边界")
    payload["stages"][1].update(action="DO_NOTHING", adjustment="")
    with caplog.at_level(logging.INFO, logger="start"):
        proposal = await propose(h, payload, feedback="设计已更新，实现可以照旧吗？")
    assert [(s.stage, s.type, s.adjustment) for s in proposal.stage_adjustments] == [
        ("design", A.OPTIMIZE, "设计需要补充边界"),
        ("build", A.OPTIMIZE, "根据前序依赖的变化调整当前执行和结果"),
    ]
    assert proposal.type is A.OPTIMIZE
    assert proposal.rerun == ("design", "build")
    assert cascade_log_lines(caplog) == [
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=build from=DO_NOTHING to=OPTIMIZE cause=cascade",
    ]
    _validate_derived_projection(h.snapshot, proposal)


@pytest.mark.asyncio
async def test_repair_recomputes_overall_action_and_conclusion(replanning):
    h = replanning
    # design has not passed acceptance, so its DO_NOTHING verdict cannot be
    # carried forward: it is floored to RE_DO, build cascades to RE_DO, and
    # the planner's overall OPTIMIZE decision is recomputed to re-execute.
    current = h.snapshot.current()
    h.snapshot.rollouts[0] = replace(
        current,
        stages=[replace(current.stages[0], status=S.RUNNING), current.stages[1]],
    )
    proposal = await propose(h, decision(A.OPTIMIZE), feedback="处理一下当前任务")
    assert [(s.stage, s.type, s.adjustment) for s in proposal.stage_adjustments] == [
        ("design", A.RE_DO, "重做"),
        ("build", A.RE_DO, "重做"),
    ]
    assert proposal.type is A.RE_DO
    assert "结论：需要调整，将重新执行。" in proposal.message
    assert proposal.rerun == ("design", "build")
    _validate_derived_projection(h.snapshot, proposal)


@pytest.mark.asyncio
async def test_consultation_do_nothing_is_never_repaired(replanning, caplog):
    import logging

    h = replanning
    # build is not carryable here, yet an overall DO_NOTHING consultation must
    # stay inert: no stage may be promoted and nothing may join a rerun.
    with caplog.at_level(logging.INFO, logger="start"):
        proposal = await propose(h, decision(A.DO_NOTHING), feedback="现在进展怎样？")
    assert proposal.type is A.DO_NOTHING
    assert [(s.stage, s.type, s.adjustment) for s in proposal.stage_adjustments] == [
        ("design", A.DO_NOTHING, ""),
        ("build", A.DO_NOTHING, ""),
    ]
    assert cascade_log_lines(caplog) == []
    _validate_derived_projection(h.snapshot, proposal)
