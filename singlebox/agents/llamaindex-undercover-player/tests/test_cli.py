"""Composition-root tests for the LlamaIndex OpenAILike adapter."""

from __future__ import annotations

from llamaindex_player.cli import build_llm
from llamaindex_player.config import Settings


def _settings(**overrides) -> Settings:
    values = {
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-test",
        "model": "deepseek-chat",
    }
    values.update(overrides)
    return Settings(**values)


def test_build_llm_sends_thinking_switch_via_extra_body():
    llm = build_llm(_settings(disable_thinking=True))
    assert llm.metadata.is_chat_model is True
    assert llm.metadata.is_function_calling_model is False
    assert llm.model == "deepseek-chat"
    assert llm.api_base == "https://api.deepseek.com"
    assert llm.additional_kwargs == {"extra_body": {"thinking": {"type": "disabled"}}}


def test_build_llm_omits_thinking_switch_when_disabled():
    llm = build_llm(_settings(disable_thinking=False))
    assert llm.additional_kwargs == {}
