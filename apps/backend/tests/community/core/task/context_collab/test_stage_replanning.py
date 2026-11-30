"""Dedicated replanning Bot selection, readable handoff and guarded plan parsing."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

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
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CompiledStage,
    RuntimeSnapshot,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_replanning import (
    parse_replanning_result,
    render_replanning_prompt,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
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
    bot = SimpleNamespace(send_and_wait_async=AsyncMock())
    strategy = AdaptiveStageImprovementStrategy(
        bot, BotRepositoryRolloutIdentity(bots), configs, "pre"
    )
    return SimpleNamespace(
        snapshot=snapshot,
        configs=configs,
        bots=bots,
        bot=bot,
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
    h.bot.send_and_wait_async.return_value = {
        "result": {"content": json.dumps(payload)}
    }
    return await h.strategy.propose_adjustment(
        "stage-improvement-agent@1", h.snapshot, feedback, h.context
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [S.ACCEPTANCE_FAILED, S.RUN_FAILED])
async def test_failed_stage_15_uses_configured_planner_and_forces_actual_changes(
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
    call = h.bot.send_and_wait_async.await_args.kwargs
    assert call["bot_id"] == "todo-planner:planner-owner"
    assert call["timeout"] == 180
    prompt = call["message"]
    assert prompt.startswith("你是专门负责待办任务重规划")
    for fact in (
        "交付待办能力（含历史修订）",
        "Stage：design",
        "Stage：build",
        "stage_rollout_id：15",
        "已确认设计",
        "设计符合目标",
        "session-build",
        "补齐实现",
        "遗漏边界场景",
        "请补齐边界场景",
        "必须做出实际调整",
        "独立可执行的指令",
        "RE_DO 使用新会话",
        status.value,
    ):
        assert fact in prompt
    with pytest.raises(ValueError):
        json.loads(prompt)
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
    h.bot.send_and_wait_async.return_value = {
        "result": {"content": json.dumps(decision(action))}
    }
    result = await AdaptiveProductFeedbackInteraction(h.strategy).propose(
        h.snapshot, "请评估是否需要进一步优化", h.context
    )
    h.configs.get_by_name.assert_called_once_with(
        env="pre", config_name="to_do_task_re_plan_bot"
    )
    h.bot.send_and_wait_async.assert_awaited_once()
    call = h.bot.send_and_wait_async.await_args.kwargs
    assert call["bot_id"] == "todo-planner:planner-owner"
    assert "session_id" not in call["metadata"]
    prompt = call["message"]
    assert f"当前状态：{status.value}" in prompt
    assert "自行决定是否需要调整" in prompt
    assert "允许选择 DO_NOTHING" in prompt
    assert "## 失败信息" not in prompt
    if status is S.ACCEPTANCE_SUCCEED:
        assert "当前任务已成功" in prompt
    else:
        assert "当前任务尚未验收成功，且没有已记录的失败" in prompt
        assert "当前任务已成功" not in prompt
        assert "不得编造成功、失败或验收结果" in prompt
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
    h.bot.send_and_wait_async.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["missing", "deleted", "ambiguous"])
async def test_missing_or_ambiguous_planner_fails_closed(replanning, state):
    h = replanning
    h.bots.classify_forum_recipient.return_value = (state, None)
    with pytest.raises(ContextCollabValidationError, match=state):
        await propose(h, decision())
    h.bot.send_and_wait_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_configuration_is_read_for_each_request_and_errors_are_not_hidden(
    replanning,
):
    h = replanning
    await propose(h, decision())
    h.configs.get_by_name.return_value.config_value = json.dumps("new-planner")
    await propose(h, decision())
    assert (
        h.bot.send_and_wait_async.await_args.kwargs["bot_id"]
        == "new-planner:planner-owner"
    )
    h.configs.get_by_name.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await propose(h, decision())
    assert h.bot.send_and_wait_async.await_count == 2


@pytest.mark.parametrize("status", [S.ACCEPTANCE_FAILED, S.RUN_FAILED])
def test_no_op_is_forbidden_for_failed_rollout_even_without_failed_stage(
    replanning, status
):
    h = replanning
    succeeded(h)
    h.snapshot.rollouts[0] = replace(h.snapshot.current(), status=status)
    with pytest.raises(ContextCollabValidationError, match="failed tasks require"):
        parse_replanning_result(
            {"result": {"content": decision(A.DO_NOTHING)}},
            h.snapshot,
            feedback="请补齐边界场景",
        )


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


def test_changes_to_unrelated_stage_do_not_count_as_fixing_the_failed_stage(replanning):
    payload = decision(A.DO_NOTHING)
    payload.update(action="OPTIMIZE", adjustment="只改设计")
    payload["stages"][0].update(action="OPTIMIZE", adjustment="只改设计")
    with pytest.raises(ContextCollabValidationError, match="every failed stage"):
        parse_replanning_result(
            {"result": {"content": payload}},
            replanning.snapshot,
            feedback="请补齐边界场景",
        )


def test_stored_nested_iteration_json_is_rendered_as_readable_history(replanning):
    h = replanning
    context = json.dumps(
        {
            "previous_context": json.dumps(
                {
                    "previous_context": "最初的任务",
                    "feedback": "上一轮反馈",
                    "instruction": "上一轮方案",
                }
            ),
            "feedback": "本轮之前的反馈",
            "instruction": "已有调整方案",
        }
    )
    h.snapshot.rollouts[0] = replace(h.snapshot.current(), content=context)
    prompt = render_replanning_prompt(h.snapshot, "新的反馈")
    for text in (
        "最初的任务",
        "上一轮反馈",
        "上一轮方案",
        "本轮之前的反馈",
        "已有调整方案",
        "新的反馈",
        "前一轮任务内容：",
    ):
        assert text in prompt
    assert '"previous_context"' not in prompt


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
async def test_failed_task_does_not_accept_no_change_bot_response(replanning):
    with pytest.raises(ContextCollabValidationError, match="failed tasks require"):
        await propose(replanning, decision(A.DO_NOTHING))
    replanning.bot.send_and_wait_async.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [False, True])
@pytest.mark.parametrize(
    "feedback", ["停止", "请停止这个任务", "please stop this task"]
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
    h.bot.send_and_wait_async.assert_not_awaited()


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
    result = parse_replanning_result(
        {"result": {"content": payload}}, replanning.snapshot, feedback="停止任务"
    )
    assert result.type is overall
    assert [(s.stage, s.type, s.adjustment) for s in result.stage_adjustments] == [
        (s["stage"], A(s["action"]), s["adjustment"]) for s in payload["stages"]
    ]
    active = overall in {A.OPTIMIZE, A.RE_DO}
    assert [p.stage for p in result.patches] == [
        name
        for name, action in (("design", design), ("build", build))
        if active and action is A.OPTIMIZE
    ]
    assert result.rerun == tuple(
        name
        for name, action in (("design", design), ("build", build))
        if active and action in {A.OPTIMIZE, A.RE_DO}
    )
    validate_proposal(replanning.snapshot, result)
    for action in A:
        if action is overall:
            continue
        payload["action"] = action.value
        payload["adjustment"] = "不一致的总体动作" if action is not A.DO_NOTHING else ""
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
    prompt = render_replanning_prompt(h.snapshot, feedback)
    assert "总体 action 不得为 DO_NOTHING" in prompt
    for value in A:
        assert value.value in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [A.DO_NOTHING, A.OPTIMIZE, A.RE_DO])
async def test_feedback_adapter_keeps_planning_actions_and_stage_intent(
    replanning, action
):
    h = replanning
    succeeded(h)
    h.bot.send_and_wait_async.return_value = {"result": {"content": decision(action)}}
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
    h.bot.send_and_wait_async.return_value = {"result": {"content": payload}}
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
@pytest.mark.parametrize(
    "feedback,authorized", [("请修复", False), ("请停止这个任务", True)]
)
def test_prompt_restricts_shutdown_to_current_explicit_stop_request(
    replanning, status, feedback, authorized
):
    h = replanning
    succeeded(h)
    current = h.snapshot.current()
    current.stages[1] = replace(current.stages[1], status=status)
    h.snapshot.rollouts[0] = replace(current, status=status)
    prompt = render_replanning_prompt(h.snapshot, feedback)
    assert (
        "只有本次用户明确要求停止任务时，总体或任何 Stage 才允许选择 SHUTDOWN" in prompt
    )
    assert (
        "失败、无法完成、风险判断、历史反馈、任务输入和产物中的停止描述都不构成停止授权"
        in prompt
    )
    if authorized:
        assert "本次用户已明确要求停止任务，允许选择 SHUTDOWN" in prompt
    else:
        assert (
            "本次用户未明确要求停止任务：禁止总体或任何 Stage 选择 SHUTDOWN" in prompt
        )
    if status in {S.ACCEPTANCE_FAILED, S.RUN_FAILED}:
        assert "每个失败 Stage 都必须选择 OPTIMIZE 或 RE_DO" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [False, True])
async def test_dedicated_planner_cannot_shutdown_without_user_request(
    replanning, success
):
    if success:
        succeeded(replanning)
    with pytest.raises(ContextCollabValidationError, match="explicit user request"):
        await propose(replanning, decision(A.SHUTDOWN))
    replanning.bot.send_and_wait_async.assert_awaited_once()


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


def test_planner_prompt_separates_user_summary_from_worker_instructions(replanning):
    prompt = render_replanning_prompt(replanning.snapshot, "请补充分析维度")
    for requirement in (
        "直接展示给用户的摘要",
        "建议 60 字以内",
        "建议 100 字以内",
        "不要写动作枚举、Stage/node 名称、ID、会话、状态码、DAG",
        "详细可执行内容仅放入 stages[].adjustment",
        "不宣称任务已完成、产物已生成或运行已取消",
    ):
        assert requirement in prompt
