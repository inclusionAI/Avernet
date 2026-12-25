"""Drive the real Google ADK LlmAgent + Runner + InMemorySessionService offline."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from google_adk_player.agent import GoogleAdkPlayer
from google_adk_player.config import normalize_litellm_model
from google_adk_player.domain import READY_TEXT, PlayerTask


class ScriptedLlm(BaseLlm):
    """Deterministic BaseLlm returning queued JSON strings through ADK Runner."""

    model: str = "scripted-test"
    outputs: list[str]
    seen_requests: list[str] = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        user_texts = [
            p.text
            for c in (llm_request.contents or [])
            if c.role == "user"
            for p in (c.parts or [])
            if p.text
        ]
        self.seen_requests.append(json.dumps(user_texts, ensure_ascii=False))
        raw = self.outputs.pop(0)
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=raw)]),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=12,
                candidates_token_count=6,
            ),
        )


async def test_speech_retries_on_word_leak_then_succeeds():
    llm = ScriptedLlm(
        outputs=[
            json.dumps({"text": "这把雨伞真方便。"}, ensure_ascii=False),
            json.dumps({"text": "天气变化时会随身带上它。"}, ensure_ascii=False),
        ],
        seen_requests=[],
    )
    player = GoogleAdkPlayer(llm, timeout=10, output_retries=2)
    task = PlayerTask(
        "speech",
        "speak_2",
        "你是2号，词是【雨伞】。",
        '{"history": []}',
        "1号: 常用工具",
        2,
        "雨伞",
        25,
    )
    ans = await player.answer(task)
    assert ans.text == "天气变化时会随身带上它。"
    assert ans.requests == 2
    assert ans.input_tokens == 24
    assert ans.output_tokens == 12
    assert "private word" in llm.seen_requests[1]


async def test_vote_hides_upstream_and_rejects_pk_abstain():
    llm = ScriptedLlm(
        outputs=[
            '```json\n{"target": null}\n```',
            '{"target": 3}',
        ],
        seen_requests=[],
    )
    player = GoogleAdkPlayer(llm, timeout=10, output_retries=2)
    task = PlayerTask(
        "vote",
        "vote_2",
        "PK投票，可以投：1号、3号；禁止弃权。",
        '{"history": []}',
        "HIDDEN_UPSTREAM_BALLOT",
        2,
        "雨伞",
        10,
        (1, 3),
        False,
    )
    ans = await player.answer(task)
    assert ans.text == "我投3号"
    assert ans.requests == 2
    assert "HIDDEN_UPSTREAM_BALLOT" not in llm.seen_requests[0]


async def test_ready_short_circuits_without_llm_call():
    llm = ScriptedLlm(outputs=[], seen_requests=[])
    player = GoogleAdkPlayer(llm)
    task = PlayerTask("ready", "vote_start", "准备", "{}", "", 0, "", 100)
    ans = await player.answer(task)
    assert ans.text == READY_TEXT
    assert ans.requests == 0
    assert llm.seen_requests == []


async def test_eulogy_exposes_private_context():
    llm = ScriptedLlm(outputs=['{"text": "刚才1号说法有点奇怪。"}'], seen_requests=[])
    player = GoogleAdkPlayer(llm)
    task = PlayerTask("eulogy", "", "你在第1轮被投出局了。", "{}", "", 4, "保温杯", 25)
    ans = await player.answer(task)
    assert ans.text == "刚才1号说法有点奇怪。"
    assert "保温杯" in llm.seen_requests[0]


async def test_exhausted_retries_raise_value_error():
    llm = ScriptedLlm(outputs=['{"target": 2}', '{"target": 2}', '{"target": 9}'], seen_requests=[])
    player = GoogleAdkPlayer(llm, output_retries=2)
    task = PlayerTask("vote", "vote_2", "PK", "{}", "", 2, "雨伞", 10, (1, 3), False)
    with pytest.raises(ValueError, match="exhausted retries"):
        await player.answer(task)


def test_normalize_litellm_model():
    assert normalize_litellm_model("deepseek-chat") == "openai/deepseek-chat"
    assert normalize_litellm_model("openai/qwen-plus") == "openai/qwen-plus"
    with pytest.raises(ValueError):
        normalize_litellm_model("   ")


async def test_vote_extracts_last_json_object_from_reasoning_text():
    llm = ScriptedLlm(
        outputs=['先排除示例 {"note": "ignore"}，结合发言判断最终为 {"target": 3}'],
        seen_requests=[],
    )
    player = GoogleAdkPlayer(llm, timeout=10, output_retries=1)
    task = PlayerTask("vote", "vote_2", "普通投票", "{}", "", 2, "雨伞", 10, (1, 3), True)
    ans = await player.answer(task)
    assert ans.text == "我投3号"
    assert ans.requests == 1


async def test_vote_canonical_ballot_fallback_still_enforces_pk_rules():
    llm = ScriptedLlm(outputs=["我弃权", "我投2号", "我投3号"], seen_requests=[])
    player = GoogleAdkPlayer(llm, timeout=10, output_retries=2)
    task = PlayerTask("vote", "vote_2", "PK投票", "{}", "", 2, "雨伞", 10, (1, 3), False)
    ans = await player.answer(task)
    assert ans.text == "我投3号"
    assert ans.requests == 3
