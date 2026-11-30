"""Differential LLM progress summaries for Product-backed Todo stages."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

_PROMPT_VERSION = "todo-progress-diff-v2"
_DISABLED_SENTINEL = "[bbs llm disabled]"
_MAX_PROMPT_MESSAGES = 200
_MAX_PROMPT_TEXT = 500
_MAX_COMPLETION_TOKENS = 8192
_MAX_SUMMARY_LENGTH = 80
_MAX_ONGOING_LENGTH = 80


@dataclass(frozen=True)
class TodoProgressIncrement:
    """The newest material progress point and the currently ongoing work."""

    summary: str
    ongoing: str
    model_version: str


@runtime_checkable
class TodoProgressLLMProtocol(Protocol):
    async def summarize_progress(
        self,
        *,
        stage_name: str,
        stage_status: str,
        previous_summary: str,
        previous_ongoing: str,
        messages: list[Any],
        now: datetime,
    ) -> TodoProgressIncrement: ...


class TodoProgressLLMService(TodoProgressLLMProtocol):
    """Build a strict incremental prompt around an injected completion seam."""

    def __init__(self, summarizer: object) -> None:
        summarize = getattr(summarizer, "summarize", None)
        if not callable(summarize):
            raise ValueError("progress summarizer requires summarize(prompt)")
        self._summarize = summarize

    async def summarize_progress(
        self,
        *,
        stage_name: str,
        stage_status: str,
        previous_summary: str,
        previous_ongoing: str,
        messages: list[Any],
        now: datetime,
    ) -> TodoProgressIncrement:
        rendered = _render_messages(messages[:_MAX_PROMPT_MESSAGES])
        prompt = "\n".join(
            (
                "你负责生成待办阶段的增量进度，不做状态机决策。",
                "请基于上一条摘要和新增运行消息，只提炼本周期真正出现的新信息。",
                "输出必须是 JSON，字段：summary、ongoing。",
                "summary 是不超过 80 字的增量结论，只写本周期最重要的一个已验证结果或状态变化；没有实质进展时必须为空字符串。",
                "summary 禁止写时间戳、禁止用分号串联多条事件、禁止罗列执行过程；当前动作只写入 ongoing。",
                "若运行消息包含多个动作，应合并为一个面向用户的关键结果，舍弃安装、写脚本、启动命令等低价值实现细节。",
                "ongoing 是当前正在做的一个事项，不超过 80 字，不重复已完成历史；没有新信息时沿用 previous_ongoing。",
                "禁止编造完成、禁止重复 previous_summary、禁止把状态仍在运行的同一件事写成完成。",
                '正例：{"summary":"已生成分析图表。","ongoing":"正在检查图表质量并编写报告。"}',
                "反例 summary：09:28执行脚本；09:29生成图表；开始自查并准备写报告。",
                "",
                f"现在时间：{now.isoformat()}",
                f"阶段名称：{stage_name}",
                f"阶段状态：{stage_status}",
                f"上一条摘要：{previous_summary or '<无>'}",
                f"上一次正在进行：{previous_ongoing or '<无>'}",
                "运行消息：",
                rendered,
                "",
                '只输出 JSON，例如：{"summary":"","ongoing":"上一状态"}',
            )
        )
        response = await self._summarize(prompt, max_tokens=_MAX_COMPLETION_TOKENS)
        if not isinstance(response, str) or response.strip() == _DISABLED_SENTINEL:
            raise ValueError("progress summarizer is unavailable")
        summary, ongoing = _parse_response(response)
        return TodoProgressIncrement(
            summary=summary,
            ongoing=ongoing,
            model_version=_PROMPT_VERSION,
        )


def _render_messages(messages: list[Any]) -> str:
    rows: list[str] = []
    for index, message in enumerate(messages, start=1):
        if not isinstance(message, dict):
            rows.append(f"{index}. <非对象消息>")
            continue
        text = _prompt_text(message)
        occurred = _prompt_text(message, keys=("created_at", "timestamp"))
        if occurred:
            rows.append(f"{index}. [{occurred}] {text}")
        else:
            rows.append(f"{index}. {text}")
    return "\n".join(rows)


def _prompt_text(message: dict[str, Any], *, keys: tuple[str, ...] = ()) -> str:
    if not keys:
        keys = ("text", "content", "message")
    for key in keys:
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:_MAX_PROMPT_TEXT]
        if isinstance(value, dict):
            nested = value.get("text")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()[:_MAX_PROMPT_TEXT]
            nested = value.get("content")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()[:_MAX_PROMPT_TEXT]
    return ""


def _parse_response(value: str) -> tuple[str, str]:
    normalized = value.strip()
    if normalized.startswith("```"):
        normalized = normalized.strip("`")
        if normalized.startswith("json"):
            normalized = normalized[4:]
    try:
        payload = json.loads(normalized)
    except json.JSONDecodeError as exc:
        raise ValueError("progress summarizer response is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("progress summarizer response is not a JSON object")
    summary = _bounded_text(payload.get("summary"), _MAX_SUMMARY_LENGTH)
    ongoing = _bounded_text(payload.get("ongoing"), _MAX_ONGOING_LENGTH)
    if not ongoing:
        raise ValueError("progress summary ongoing work is required")
    return summary, ongoing


def _bounded_text(value: object, maximum: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("progress summary fields must be text")
    normalized = " ".join(value.strip().split())
    return normalized[:maximum]


def message_digest(messages: list[Any]) -> str:
    """Hash the bounded raw message set so unchanged sessions skip the LLM."""

    normalized = json.dumps(
        [_normalizable_message(message) for message in messages],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _normalizable_message(message: Any) -> Any:
    if not isinstance(message, dict):
        return repr(message)
    return {
        key: value
        for key, value in sorted(message.items())
        if key
        in {
            "id",
            "message_id",
            "role",
            "text",
            "content",
            "message",
            "error_code",
            "created_at",
            "timestamp",
        }
    }


__all__ = [
    "TodoProgressIncrement",
    "TodoProgressLLMProtocol",
    "TodoProgressLLMService",
    "message_digest",
]
