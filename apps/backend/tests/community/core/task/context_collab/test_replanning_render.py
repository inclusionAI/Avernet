"""A successor dispatch carries only per-stage adjustments, never raw feedback."""

import json

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    StageAdjustment,
)
from agentclaw.community.core.task.context_collab.l5_methods.replanning_context import (
    SCHEMA,
    ReplanningContext,
    decode_replanning_context,
)


def test_render_optimize_continuing_has_only_stage_adjustment():
    context = ReplanningContext(
        A.OPTIMIZE,
        "原始任务内容",
        "用户反馈原文",
        "",
        (StageAdjustment("d2", A.OPTIMIZE, "补齐边界"),),
    )

    message = context.render("d2", continuing=True)

    assert message == (
        "继续在当前会话中优化本阶段任务。\n"
        "Stage d2：本阶段调整优化要求：\n"
        "补齐边界"
    )
    assert "当前用户反馈" not in message
    assert "原始任务内容" not in message
    assert "用户反馈原文" not in message


def test_render_optimize_fresh_includes_original_content():
    context = ReplanningContext(
        A.OPTIMIZE,
        "原始任务内容",
        "用户反馈原文",
        "",
        (StageAdjustment("d2", A.OPTIMIZE, "补齐边界"),),
    )

    message = context.render("d2", continuing=False)

    assert message == (
        "执行本阶段任务。\n"
        "原始任务内容（Collet.content）：\n"
        "原始任务内容\n"
        "Stage d2：本阶段调整优化要求：\n"
        "补齐边界"
    )
    assert "用户反馈原文" not in message
    assert "当前用户反馈" not in message


def test_render_redo_includes_stage_redo_requirement():
    context = ReplanningContext(
        A.RE_DO,
        "原始任务内容",
        "用户反馈原文",
        "",
        (StageAdjustment("d2", A.RE_DO, "补齐边界"),),
    )

    message = context.render("d2", continuing=False)

    assert message == (
        "执行本阶段任务。\n"
        "原始任务内容（Collet.content）：\n"
        "原始任务内容\n"
        "Stage d2：本阶段重做要求：\n"
        "补齐边界\n"
        "不沿用历史会话，请基于原始任务内容重新执行。"
    )
    assert "用户反馈原文" not in message
    assert "当前用户反馈" not in message


def test_render_continuing_with_redo_decision_uses_optimize_semantics():
    """An OLD envelope's per-stage RE_DO must not undo a live continuation."""
    context = ReplanningContext(
        A.OPTIMIZE,
        "原始任务内容",
        "用户反馈原文",
        "",
        (StageAdjustment("d2", A.RE_DO, "补齐边界"),),
    )
    assert context.reuses_session("d2") is False

    message = context.render("d2", continuing=True)

    assert message == (
        "继续在当前会话中优化本阶段任务。\n"
        "Stage d2：本阶段调整优化要求：\n"
        "补齐边界"
    )
    assert "本阶段重做要求" not in message
    assert "不沿用历史会话" not in message


def test_render_old_envelope_with_feedback_never_surfaces_it():
    envelope = json.dumps(
        {
            "schema_version": SCHEMA,
            "action": "OPTIMIZE",
            "original_content": "原始任务内容",
            "previous_context": "原始任务内容",
            "feedback": "历史轮反馈原文",
            "instruction": "",
            "stage_adjustments": [
                {"stage": "d2", "type": "OPTIMIZE", "adjustment": "补齐边界"}
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    context = decode_replanning_context(envelope)
    assert context is not None and context.feedback == "历史轮反馈原文"

    for message in (
        context.render("d2", continuing=True),
        context.render("d2", continuing=False),
    ):
        assert "当前用户反馈" not in message
        assert "历史轮反馈原文" not in message
        assert "Stage d2：本阶段调整优化要求：" in message
