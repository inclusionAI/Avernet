"""Tests for the Todo progress summary completion adapter."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from agentclaw.community.core.task.todos.progress_summary import TodoProgressLLMService


class _Summarizer:
    def __init__(
        self,
        response: str = '{"summary":"已完成新增调查","ongoing":"正在整理结论"}',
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
            previous_summary="已完成初步调查",
            previous_ongoing="正在分析历史消息",
            messages=[{"text": "新增运行消息"}],
            now=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc),
        )
    )

    assert len(summarizer.calls) == 1
    prompt, max_tokens = summarizer.calls[0]
    assert max_tokens == 8192
    assert "需求分析" in prompt
    assert "只写本周期最重要的一个已验证结果或状态变化" in prompt
    assert "禁止写时间戳" in prompt
    assert "禁止用分号串联多条事件" in prompt
    assert "当前动作只写入 ongoing" in prompt
    assert "必须展示时间和新动作/新结果" not in prompt
    assert result.summary == "已完成新增调查"
    assert result.ongoing == "正在整理结论"
    assert result.model_version == "todo-progress-diff-v2"


def test_progress_summary_bounds_result_and_ongoing_text() -> None:
    summarizer = _Summarizer(
        '{"summary":"' + "结" * 100 + '","ongoing":"' + "做" * 100 + '"}'
    )
    service = TodoProgressLLMService(summarizer)

    result = asyncio.run(
        service.summarize_progress(
            stage_name="需求分析",
            stage_status="RUNNING",
            previous_summary="",
            previous_ongoing="",
            messages=[{"text": "新增运行消息"}],
            now=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc),
        )
    )

    assert result.summary == "结" * 80
    assert result.ongoing == "做" * 80
