"""Drive the real LlamaIndex LLM + PromptTemplate + PydanticOutputParser stack offline."""

from __future__ import annotations

import pytest
from conftest import node_prompt
from llama_index.core.base.llms.types import (
    ChatMessage,
    ChatResponse,
    ChatResponseAsyncGen,
    ChatResponseGen,
    CompletionResponse,
    CompletionResponseAsyncGen,
    CompletionResponseGen,
    LLMMetadata,
)
from llama_index.core.llms import LLM
from pydantic import Field

from llamaindex_player.agent import LlamaIndexPlayer
from llamaindex_player.domain import READY_TEXT, PlayerTask
from llamaindex_player.envelope import parse_task


class ScriptedLlm(LLM):
    """Deterministic LlamaIndex LLM returning queued raw strings."""

    outputs: list[str] = Field(default_factory=list)
    seen_requests: list[str] = Field(default_factory=list)
    prompt_tokens: int = 12
    completion_tokens: int = 6

    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(
            is_chat_model=False,
            is_function_calling_model=False,
            model_name="scripted-test",
        )

    @classmethod
    def class_name(cls) -> str:
        return "scripted_llm"

    def _next(self, prompt: str) -> CompletionResponse:
        self.seen_requests.append(prompt)
        raw = self.outputs.pop(0)
        return CompletionResponse(
            text=raw,
            additional_kwargs={
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
            },
        )

    def complete(self, prompt: str, formatted: bool = False, **kwargs) -> CompletionResponse:
        return self._next(prompt)

    def stream_complete(
        self, prompt: str, formatted: bool = False, **kwargs
    ) -> CompletionResponseGen:
        raise NotImplementedError

    async def acomplete(self, prompt: str, formatted: bool = False, **kwargs) -> CompletionResponse:
        return self._next(prompt)

    async def astream_complete(
        self, prompt: str, formatted: bool = False, **kwargs
    ) -> CompletionResponseAsyncGen:
        raise NotImplementedError

    def chat(self, messages: list[ChatMessage], **kwargs) -> ChatResponse:
        raise NotImplementedError

    def stream_chat(self, messages: list[ChatMessage], **kwargs) -> ChatResponseGen:
        raise NotImplementedError

    async def achat(self, messages: list[ChatMessage], **kwargs) -> ChatResponse:
        raise NotImplementedError

    async def astream_chat(self, messages: list[ChatMessage], **kwargs) -> ChatResponseAsyncGen:
        raise NotImplementedError


async def test_speech_retries_on_word_leak_then_succeeds():
    llm = ScriptedLlm(
        outputs=[
            '{"text": "这把雨伞真方便。"}',
            '{"text": "天气变化时会随身带上它。"}',
        ]
    )
    player = LlamaIndexPlayer(llm, timeout=10, output_retries=2)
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
        ]
    )
    player = LlamaIndexPlayer(llm, timeout=10, output_retries=2)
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
    llm = ScriptedLlm(outputs=[])
    player = LlamaIndexPlayer(llm)
    task = PlayerTask("ready", "vote_start", "准备", "{}", "", 0, "", 100)
    ans = await player.answer(task)
    assert ans.text == READY_TEXT
    assert ans.requests == 0
    assert llm.seen_requests == []


async def test_eulogy_exposes_private_context():
    llm = ScriptedLlm(outputs=['{"text": "刚才1号说法有点奇怪。"}'])
    player = LlamaIndexPlayer(llm)
    task = PlayerTask("eulogy", "", "你在第1轮被投出局了。", "{}", "", 4, "保温杯", 25)
    ans = await player.answer(task)
    assert ans.text == "刚才1号说法有点奇怪。"
    assert "保温杯" in llm.seen_requests[0]


async def test_exhausted_retries_raise_value_error():
    llm = ScriptedLlm(outputs=['{"target": 2}', '{"target": 2}', '{"target": 9}'])
    player = LlamaIndexPlayer(llm, output_retries=2)
    task = PlayerTask("vote", "vote_2", "PK", "{}", "", 2, "雨伞", 10, (1, 3), False)
    with pytest.raises(ValueError, match="exhausted retries"):
        await player.answer(task)


async def test_vote_extracts_last_json_object_from_reasoning_text():
    llm = ScriptedLlm(outputs=['先排除示例 {"note": "ignore"}，结合发言判断最终为 {"target": 3}'])
    player = LlamaIndexPlayer(llm, timeout=10, output_retries=1)
    task = PlayerTask("vote", "vote_2", "普通投票", "{}", "", 2, "雨伞", 10, (1, 3), True)
    ans = await player.answer(task)
    assert ans.text == "我投3号"
    assert ans.requests == 1


async def test_regular_vote_rejects_abstain_when_usable_speech_and_targets_exist():
    task = parse_task(
        node_prompt(
            "vote_2",
            "你是2号，词是【雨伞】。\n可以投：1号、3号；不能投自己。只输出「我投N号」或「我弃权」。",
            {
                "alive": ["1号 玩家1", "2号 玩家2", "3号 玩家3"],
                "history": [
                    {
                        "round": 1,
                        "speeches": [{"seat": 1, "player": "玩家1", "text": "下雨会带着。"}],
                    }
                ],
            },
        )
    )
    assert task.allow_abstain is False
    llm = ScriptedLlm(outputs=['{"target": null}', '{"target": 3}'])
    player = LlamaIndexPlayer(llm, timeout=10, output_retries=2)
    ans = await player.answer(task)
    assert ans.text == "我投3号"
    assert ans.requests == 2


async def test_regular_vote_allows_abstain_without_usable_speech():
    task = parse_task(
        node_prompt(
            "vote_2",
            "你是2号，词是【雨伞】。\n可以投：1号、3号；不能投自己。只输出「我投N号」或「我弃权」。",
            {"alive": ["1号 玩家1", "2号 玩家2", "3号 玩家3"], "history": []},
        )
    )
    assert task.allow_abstain is True
    llm = ScriptedLlm(outputs=['{"target": null}'])
    player = LlamaIndexPlayer(llm, timeout=10, output_retries=2)
    ans = await player.answer(task)
    assert ans.text == "我弃权"
    assert ans.requests == 1


async def test_vote_canonical_ballot_fallback_still_enforces_pk_rules():
    llm = ScriptedLlm(outputs=["我弃权", "我投2号", "我投3号"])
    player = LlamaIndexPlayer(llm, output_retries=2)
    task = PlayerTask("vote", "vote_2", "PK投票", "{}", "", 2, "雨伞", 10, (1, 3), False)
    ans = await player.answer(task)
    assert ans.text == "我投3号"
    assert ans.requests == 3
