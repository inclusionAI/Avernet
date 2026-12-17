"""Explicit-stop vocabulary cannot mistake data or ambiguous feedback for consent."""

import pytest

from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
    is_explicit_shutdown_request,
)


@pytest.mark.parametrize(
    "feedback",
    [
        "SHUTDOWN",
        " shutdown。 ",
        "停止",
        "关闭",
        "结束",
        "停止执行",
        "停止任务",
        "请停止这个任务",
        "请立即停止当前待办任务！",
        "请你终止该任务的执行。",
        "麻烦你取消这个待办",
        "马上结束当前任务",
        "please stop this task",
        "Stop the task!",
        "cancel current todo",
    ],
)
def test_standalone_user_stop_command_is_explicit(feedback):
    assert is_explicit_shutdown_request(feedback)


@pytest.mark.parametrize(
    "feedback",
    [
        "",
        " ",
        "请修复",
        "失败了",
        "无法完成",
        "任务风险较高",
        "不要停止",
        "不要停止任务",
        "请不要停止这个任务",
        "不是要停止任务",
        "停止任务？",
        "能停止这个任务吗？",
        "Should I stop this task?",
        '"停止任务"',
        "`SHUTDOWN`",
        "> 停止任务",
        "用户之前说停止任务",
        "历史反馈：停止",
        "产物说明：SHUTDOWN",
        "如果无法完成就停止任务",
        "请检查停止任务的逻辑",
        "修复停止任务按钮",
        "停止的任务需要重新执行",
        "Do not stop this task",
        "please stop this task if it fails",
    ],
)
def test_ambiguous_negative_question_quoted_or_historical_text_is_not_consent(feedback):
    assert not is_explicit_shutdown_request(feedback)


def test_system_generated_stop_command_satisfies_the_consent_grammar():
    """The todo-cancellation command is itself explicit consent (CDO 20261216)."""
    assert is_explicit_shutdown_request(EXPLICIT_STOP_COMMAND)


def test_pre_fix_stop_command_still_misses_the_consent_grammar():
    """Pin the exact regression: ``待办执行`` without ``的`` is not consent."""
    assert not is_explicit_shutdown_request("请停止当前待办执行。")
