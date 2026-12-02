"""Differential LLM progress summaries for Product-backed Todo stages."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from agentclaw.community.core.task.todos.progress_projection_models import (
    TODO_PROGRESS_PHASE_MODEL_VERSION,
    TodoProgressPhase,
)

_DISABLED_SENTINEL = "[bbs llm disabled]"
_MAX_PROMPT_MESSAGES = 200
_MAX_PROMPT_TEXT = 500
_MAX_COMPLETION_TOKENS = 8192
_MAX_SUMMARY_LENGTH = 80
_MAX_ONGOING_LENGTH = 80
_MAX_MILESTONES = 6


class TodoProgressLLMUnavailableError(ValueError):
    """The backing completion port reported its documented disabled sentinel.

    ``BbsLLMProtocol.summarize`` may deliberately return the disabled sentinel
    (or a non-string payload never produced by a healthy client) when the
    deployment has not opted into the BBS LLM endpoint. Raising this subclass
    lets the projection loop distinguish a skipped tick from a model failure.
    """


@dataclass(frozen=True)
class TodoProgressIncrement:
    """The newest material progress point and the currently ongoing work."""

    phase: TodoProgressPhase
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
        previous_phase: TodoProgressPhase | None,
        previous_summary: str,
        previous_ongoing: str,
        milestones: tuple[str, ...],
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
        previous_phase: TodoProgressPhase | None,
        previous_summary: str,
        previous_ongoing: str,
        milestones: tuple[str, ...],
        messages: list[Any],
        now: datetime,
    ) -> TodoProgressIncrement:
        rendered = _render_messages(messages[:_MAX_PROMPT_MESSAGES])
        rendered_milestones = _render_milestones(milestones)
        prompt = "\n".join(
            (
                "你负责把待办运行流水归并成少量、稳定、面向用户的子步骤，不做状态机决策。",
                "输出必须是 JSON，字段：phase、summary、ongoing。",
                "phase 只能是 analysis、planning、execution、verification、delivery。",
                "phase 含义：analysis=理解需求/调查现状/定位根因；planning=形成方案和验收口径；execution=编码、配置、数据处理或产物制作；verification=测试、复核和质量检查；delivery=提交、推送、PR、发布或交付。",
                "同一工作阶段持续更新同一张子步骤卡，不得把读取文件、搜索代码、发现一条证据、执行命令或修复一个小问题拆成新子步骤。",
                "只有主要工作性质或生命周期阶段发生变化时才能切换 phase，例如 analysis→planning、planning→execution、execution→verification、verification→delivery。",
                "在同一 phase 内，连续读取文件、搜索证据、修改多个文件或运行多轮测试都必须保持原 phase。",
                "summary 不超过 80 字，描述当前 phase 已形成的最新用户可见结论；它会覆盖该 phase 的旧标题，而不是追加流水。",
                "没有新的用户可见结论时 summary 必须为空字符串，只更新 ongoing。",
                "summary 禁止写时间戳、禁止用分号串联多条事件、禁止罗列执行过程；当前动作只写入 ongoing。",
                "ongoing 是当前正在做的一个事项，不超过 80 字，不重复历史结论；没有新信息时沿用 previous_ongoing。",
                "禁止编造完成，禁止仅因多读了文件、多跑了命令或发现中间问题就切换 phase。",
                '正例：{"phase":"analysis","summary":"已定位时间显示错误源于后端 UTC 时间缺少时区标记。","ongoing":"正在确认兼容修复方案。"}',
                '反例：{"phase":"analysis","summary":"已读 schemas.py；已查 mapper；已验证 Pydantic。","ongoing":"继续调查。"}',
                "",
                f"现在时间：{now.isoformat()}",
                f"阶段名称：{stage_name}",
                f"阶段状态：{stage_status}",
                f"上一工作阶段：{previous_phase.value if previous_phase else '<无>'}",
                f"上一条摘要：{previous_summary or '<无>'}",
                f"上一次正在进行：{previous_ongoing or '<无>'}",
                "已有可见子步骤：",
                rendered_milestones,
                "运行消息：",
                rendered,
                "",
                '只输出 JSON，例如：{"phase":"execution","summary":"","ongoing":"正在实现修复。"}',
            )
        )
        response = await self._summarize(prompt, max_tokens=_MAX_COMPLETION_TOKENS)
        if not isinstance(response, str) or response.strip() == _DISABLED_SENTINEL:
            raise TodoProgressLLMUnavailableError(
                "progress summarizer is unavailable"
            )
        phase, summary, ongoing = _parse_response(response)
        return TodoProgressIncrement(
            phase=phase,
            summary=summary,
            ongoing=ongoing,
            model_version=TODO_PROGRESS_PHASE_MODEL_VERSION,
        )


def _render_milestones(milestones: tuple[str, ...]) -> str:
    visible = tuple(item for item in milestones if item.strip())[-_MAX_MILESTONES:]
    if not visible:
        return "<无>"
    return "\n".join(f"{index}. {item}" for index, item in enumerate(visible, 1))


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


def _parse_response(value: str) -> tuple[TodoProgressPhase, str, str]:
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
    try:
        phase = TodoProgressPhase(payload.get("phase"))
    except (TypeError, ValueError) as exc:
        raise ValueError("unsupported progress phase") from exc
    summary = _bounded_text(payload.get("summary"), _MAX_SUMMARY_LENGTH)
    ongoing = _bounded_text(payload.get("ongoing"), _MAX_ONGOING_LENGTH)
    if not ongoing:
        raise ValueError("progress summary ongoing work is required")
    return phase, summary, ongoing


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
    "TodoProgressPhase",
    "TodoProgressLLMProtocol",
    "TodoProgressLLMService",
    "TodoProgressLLMUnavailableError",
    "message_digest",
]
