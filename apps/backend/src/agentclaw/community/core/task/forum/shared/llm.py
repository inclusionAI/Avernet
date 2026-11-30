"""BBS-specific OpenAI-compatible LLM client.

The model endpoint, model name, timeout, token, and HTTP transport are all
injected. This client shares no configuration or secret with the Harness
health-check LLM, so BBS cannot accidentally consume another feature's quota.
Both background tasks consume this same client through ``BbsLLMProtocol``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agentclaw.community.core.task.forum.shared.protocols import BbsLLMProtocol
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.http_client import HttpClient
from agentclaw.community.plugin_api.secret_resolver import SecretResolver

logger = get_logger()

BBS_LLM_DISABLED = "[bbs llm disabled]"
_MISSING = object()


class OpenAICompatibleBbsLLM(BbsLLMProtocol):
    """Minimal one-shot chat-completion client for backend BBS tasks."""

    def __init__(
        self,
        *,
        base_url: str,
        secret_name: str,
        model: str,
        timeout_ms: int,
        secret_resolver: SecretResolver,
        http_client: HttpClient,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._secret_name = secret_name
        self._model = model
        self._timeout_seconds = timeout_ms / 1000.0
        self._secret_resolver = secret_resolver
        self._http = http_client
        self._token = self._resolve_token()

    def _resolve_token(self) -> str:
        if not self._base_url or not self._secret_name:
            return ""
        secret = self._secret_resolver.get_secret(self._secret_name)
        secret_value = getattr(secret, "secret_value", None)
        if secret_value is None or not str(secret_value).strip():
            return ""
        return str(secret_value)

    async def summarize(self, prompt: str, *, max_tokens: int) -> str:
        return await self._complete(prompt, max_tokens=max_tokens)

    async def generate_tags(self, prompt: str, *, max_tokens: int) -> str:
        return await self._complete(prompt, max_tokens=max_tokens)

    async def _complete(self, prompt: str, *, max_tokens: int) -> str:
        if not prompt.strip():
            raise ValueError("BBS LLM prompt must be a non-empty string")
        if max_tokens <= 0:
            raise ValueError("BBS LLM max_tokens must be positive")
        if not self._base_url or not self._token:
            return BBS_LLM_DISABLED

        body: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        response = await asyncio.to_thread(
            self._http.post,
            f"{self._base_url}/v1/chat/completions",
            headers=headers,
            json=body,
            timeout=self._timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        choice = _first_choice(payload)
        message = _choice_message(choice)
        finish_reason = _finish_reason(choice)
        content = _message_content(message)

        if content is _MISSING:
            _log_invalid_response(
                invalid_reason="missing_content",
                model=self._model,
                max_tokens=max_tokens,
                payload=payload,
                message=message,
                content=content,
                finish_reason=finish_reason,
            )
            raise ValueError(
                "BBS LLM response is missing choices[0].message.content"
            )
        if not isinstance(content, str) or not content.strip():
            invalid_reason = (
                "blank_content"
                if isinstance(content, str)
                else "non_text_content"
            )
            _log_invalid_response(
                invalid_reason=invalid_reason,
                model=self._model,
                max_tokens=max_tokens,
                payload=payload,
                message=message,
                content=content,
                finish_reason=finish_reason,
            )
            raise ValueError(
                "BBS LLM response content must be a non-empty string"
            )
        return content


def _first_choice(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    return choices[0]


def _choice_message(choice: Any) -> Any:
    if not isinstance(choice, dict):
        return None
    return choice.get("message")


def _finish_reason(choice: Any) -> str | None:
    value = choice.get("finish_reason") if isinstance(choice, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def _message_content(message: Any) -> Any:
    if not isinstance(message, dict):
        return _MISSING
    if "content" not in message:
        return _MISSING
    return message["content"]


def _safe_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _text_length(value: object) -> int | None:
    return len(value) if isinstance(value, str) else None


def _log_invalid_response(
    *,
    invalid_reason: str,
    model: str,
    max_tokens: int,
    payload: Any,
    message: Any,
    content: object,
    finish_reason: str | None,
) -> None:
    """Log response shape only; provider and message text can be sensitive."""
    choices = payload.get("choices") if isinstance(payload, dict) else None
    usage = payload.get("usage") if isinstance(payload, dict) else None
    reasoning = (
        message.get("reasoning_content") if isinstance(message, dict) else None
    )
    completion_details = (
        usage.get("completion_tokens_details")
        if isinstance(usage, dict)
        else None
    )
    logger.warning(
        "[bbs-llm] invalid completion response reason=%s model=%s "
        "max_tokens=%s finish_reason=%s content_type=%s content_length=%s "
        "reasoning_type=%s reasoning_length=%s choices_type=%s "
        "choice_count=%s message_type=%s usage_completion_tokens=%s "
        "usage_total_tokens=%s usage_reasoning_tokens=%s",
        invalid_reason,
        model,
        max_tokens,
        finish_reason,
        type(content).__name__,
        _text_length(content),
        type(reasoning).__name__,
        _text_length(reasoning),
        type(choices).__name__,
        len(choices) if isinstance(choices, list) else None,
        type(message).__name__,
        (
            _safe_int(usage.get("completion_tokens"))
            if isinstance(usage, dict)
            else None
        ),
        _safe_int(usage.get("total_tokens"))
        if isinstance(usage, dict)
        else None,
        (
            _safe_int(completion_details.get("reasoning_tokens"))
            if isinstance(completion_details, dict)
            else None
        ),
    )


__all__ = ["BBS_LLM_DISABLED", "OpenAICompatibleBbsLLM"]
