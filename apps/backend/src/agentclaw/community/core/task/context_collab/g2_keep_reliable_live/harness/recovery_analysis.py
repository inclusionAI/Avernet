"""Bounded provider observation and LLM classification for recovery probes."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ...l1_interoperate_deliver.openapi_bot_delivery import OpenApiBotDeliveryPort
from .contracts import RecoveryAssessment, RecoveryTarget
from .recovery import HealthVerdict, SessionCheckpoint

_DISABLED_SENTINEL = "[bbs llm disabled]"
_MAX_MESSAGES = 100
_MAX_TEXT = 500
_MAX_REASON = 240
_MAX_TOKENS = 800


class LLMRecoveryHealthAnalyzer:
    def __init__(self, delivery: OpenApiBotDeliveryPort, llm: object) -> None:
        summarize = getattr(llm, "summarize", None)
        if not callable(summarize):
            raise ValueError("recovery analyzer requires summarize(prompt)")
        self._delivery = delivery
        self._summarize = summarize

    async def checkpoint_and_assess(
        self, target: RecoveryTarget
    ) -> tuple[SessionCheckpoint, RecoveryAssessment]:
        route = target.route
        if route.provider != "openapi_bot":
            return _empty_checkpoint(), _inconclusive("unsupported_provider")
        try:
            runtime = await self._delivery.get_session_runtime_status(
                route.session_id,
                bot_id=f"{route.bot_id}:{route.owner_id}",
                lifecycle_stage=route.lifecycle_stage,
            )
            messages = await self._delivery.get_session_messages(
                route.session_id,
                limit=_MAX_MESSAGES,
                bot_id=f"{route.bot_id}:{route.owner_id}",
                lifecycle_stage=route.lifecycle_stage,
            )
        except Exception:
            return _empty_checkpoint(), _inconclusive("provider_query_failed")

        checkpoint = SessionCheckpoint(
            run_id=runtime.run_id,
            runtime_state=runtime.state,
            last_event_seq=runtime.last_event_seq,
            message_digest=_message_digest(messages),
            work_message_count=_work_message_count(messages),
        )
        prompt = _prompt(target, checkpoint, messages)
        try:
            response = await self._summarize(prompt, max_tokens=_MAX_TOKENS)
            assessment = _parse_assessment(response)
        except Exception:
            assessment = _inconclusive("analysis_failed")
        return checkpoint, assessment


def _empty_checkpoint() -> SessionCheckpoint:
    return SessionCheckpoint(None, None, None, "", 0)


def _inconclusive(reason: str) -> RecoveryAssessment:
    return RecoveryAssessment(HealthVerdict.INCONCLUSIVE.value, reason)


def _prompt(
    target: RecoveryTarget, checkpoint: SessionCheckpoint, messages: list[Any]
) -> str:
    rows = []
    for index, message in enumerate(messages[-_MAX_MESSAGES:], 1):
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or message.get("type") or "unknown")[:32]
        text = _message_text(message)
        if text:
            rows.append(f"{index}. [{role}] {text}")
    evidence = "\n".join(rows) or "<无可读消息>"
    allowed = ", ".join(verdict.value for verdict in HealthVerdict)
    return "\n".join(
        (
            "你是待办运行健康巡检器，只判断，不执行操作。",
            "根据运行状态和最近消息区分真实推进、合理长任务、外部等待、空转、卡住、Session已结束但Stage仍运行。",
            f"verdict 只能是：{allowed}。",
            "信息不足、接口异常或无法可靠判断时必须返回 INCONCLUSIVE。",
            '输出严格 JSON：{"verdict":"...","reason":"不超过240字"}。',
            f"Stage：{target.stage_name}",
            f"运行状态：{checkpoint.runtime_state}",
            f"run_id 是否存在：{bool(checkpoint.run_id)}",
            f"last_event_seq：{checkpoint.last_event_seq}",
            f"工作消息数：{checkpoint.work_message_count}",
            "最近消息：",
            evidence,
        )
    )


def _parse_assessment(value: object) -> RecoveryAssessment:
    if not isinstance(value, str) or value.strip() == _DISABLED_SENTINEL:
        raise ValueError("recovery analyzer unavailable")
    normalized = value.strip()
    if normalized.startswith("```"):
        normalized = normalized.strip("`")
        if normalized.startswith("json"):
            normalized = normalized[4:].strip()
    payload = json.loads(normalized)
    if not isinstance(payload, dict):
        raise ValueError("recovery assessment must be an object")
    verdict = HealthVerdict(payload.get("verdict"))
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("recovery assessment reason is required")
    return RecoveryAssessment(verdict.value, " ".join(reason.split())[:_MAX_REASON])


def _message_text(message: dict[str, Any]) -> str:
    for key in ("text", "content", "message"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:_MAX_TEXT]
        if isinstance(value, dict):
            nested = value.get("text") or value.get("content")
            if isinstance(nested, str) and nested.strip():
                return " ".join(nested.split())[:_MAX_TEXT]
    return ""


def _work_message_count(messages: list[Any]) -> int:
    count = 0
    for message in messages:
        if not isinstance(message, dict) or not _message_text(message):
            continue
        role = str(message.get("role") or message.get("type") or "").lower()
        if role in {"assistant", "tool", "agent", "bot"}:
            count += 1
    return count


def _message_digest(messages: list[Any]) -> str:
    bounded = []
    for message in messages[-_MAX_MESSAGES:]:
        if not isinstance(message, dict):
            continue
        bounded.append(
            {
                "id": message.get("id") or message.get("message_id"),
                "role": message.get("role") or message.get("type"),
                "text": _message_text(message),
                "created_at": message.get("created_at") or message.get("timestamp"),
            }
        )
    encoded = json.dumps(bounded, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()
