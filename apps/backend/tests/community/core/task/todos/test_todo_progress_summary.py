"""Tests for the Todo progress summary completion adapter."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressLLMService,
    TodoProgressLLMUnavailableError,
    TodoProgressPhase,
)


class _Summarizer:
    def __init__(
        self,
        response: str = (
            '{"phase":"analysis","summary":"已完成新增调查","ongoing":"正在整理结论"}'
        ),
    ) -> None:
        self.calls: list[tuple[str, int]] = []
        self.response = response

    async def summarize(self, prompt: str, *, max_tokens: int) -> str:
        self.calls.append((prompt, max_tokens))
        return self.response


def test_progress_summary_reserves_a_reasoning_model_completion_budget() -> None:
    summarizer = _Summarizer()
    service = TodoProgressLLMService(summarizer)

    result = asyncio.run(
        service.summarize_progress(
            stage_name="需求分析",
            stage_status="RUNNING",
            previous_phase=TodoProgressPhase.ANALYSIS,
            previous_summary="已完成初步调查",
            previous_ongoing="正在分析历史消息",
            milestones=("已完成初步调查",),
            messages=[{"text": "新增运行消息"}],
            now=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc),
        )
    )

    assert len(summarizer.calls) == 1
    prompt, max_tokens = summarizer.calls[0]
    assert max_tokens == 8192
    assert "需求分析" in prompt
    assert "同一工作阶段持续更新同一张子步骤卡" in prompt
    assert "只有主要工作性质或生命周期阶段发生变化时才能切换 phase" in prompt
    assert "analysis→planning" in prompt
    assert "在同一 phase 内" in prompt
    assert "只有工作目标切换时才能切换 phase" not in prompt
    assert "禁止写时间戳" in prompt
    assert "禁止用分号串联多条事件" in prompt
    assert "当前动作只写入 ongoing" in prompt
    assert "必须展示时间和新动作/新结果" not in prompt
    assert result.phase is TodoProgressPhase.ANALYSIS
    assert result.summary == "已完成新增调查"
    assert result.ongoing == "正在整理结论"
    assert result.model_version == "todo-progress-phase-v1"


def test_progress_summary_bounds_result_and_ongoing_text() -> None:
    summarizer = _Summarizer(
        '{"phase":"execution","summary":"'
        + "结" * 100
        + '","ongoing":"'
        + "做" * 100
        + '"}'
    )
    service = TodoProgressLLMService(summarizer)

    result = asyncio.run(
        service.summarize_progress(
            stage_name="需求分析",
            stage_status="RUNNING",
            previous_phase=None,
            previous_summary="",
            previous_ongoing="",
            milestones=(),
            messages=[{"text": "新增运行消息"}],
            now=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc),
        )
    )

    assert result.summary == "结" * 80
    assert result.ongoing == "做" * 80


def test_progress_summary_rejects_unknown_phase() -> None:
    service = TodoProgressLLMService(
        _Summarizer('{"phase":"coding","summary":"已完成修改","ongoing":"正在验证"}')
    )

    with pytest.raises(ValueError, match="unsupported progress phase"):
        asyncio.run(
            service.summarize_progress(
                stage_name="代码开发",
                stage_status="RUNNING",
                previous_phase=None,
                previous_summary="",
                previous_ongoing="正在分析",
                milestones=(),
                messages=[{"text": "开始修改代码"}],
                now=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
            )
        )


def test_progress_summary_raises_unavailable_error_for_disabled_sentinel() -> None:
    service = TodoProgressLLMService(_Summarizer("[bbs llm disabled]"))

    with pytest.raises(TodoProgressLLMUnavailableError, match="unavailable"):
        asyncio.run(
            service.summarize_progress(
                stage_name="需求分析",
                stage_status="RUNNING",
                previous_phase=None,
                previous_summary="",
                previous_ongoing="正在分析",
                milestones=(),
                messages=[{"text": "新增运行消息"}],
                now=datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
            )
        )
