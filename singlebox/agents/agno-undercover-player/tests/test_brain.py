from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from conftest import FakeModel

from agno_undercover_player.brain import AgnoPlayer
from agno_undercover_player.domain import READY_TEXT


@pytest.mark.parametrize("invalid", [None, 2, 99, True, "3"])
async def test_invalid_vote_is_repaired_with_feedback(invalid, vote_task):
    model = FakeModel([{"target": invalid}, {"target": 3}])
    result = await AgnoPlayer(model).answer(vote_task)
    assert result.text == "我投3号"
    assert result.requests == model.calls == 2
    # Rule violations and strict-schema parse failures both feed back for repair.
    assert "违反规则" in model.prompts[1] or "结构化" in model.prompts[1]
    assert result.input_tokens == 10 and result.output_tokens == 6


@pytest.mark.parametrize("invalid", ["雨伞很好用。", "下雨时把伞打开。", "长" * 26, "甲\n乙", ""])
async def test_invalid_speech_is_repaired_before_publication(invalid, speech_task):
    model = FakeModel([{"text": invalid}, {"text": "天气变化时会带着。"}])
    answer = await AgnoPlayer(model).answer(speech_task)
    assert answer.text == "天气变化时会带着。"
    assert answer.requests == 2


async def test_unstructured_output_is_repaired(speech_task):
    model = FakeModel(["不是JSON", {"text": "天气变化时会带着。"}])
    answer = await AgnoPlayer(model).answer(speech_task)
    assert answer.text == "天气变化时会带着。" and answer.requests == 2


async def test_retry_budget_has_no_rule_fallback(vote_task):
    model = FakeModel([{"target": 2}])
    with pytest.raises(RuntimeError, match="retry budget"):
        await AgnoPlayer(model, output_retries=2).answer(vote_task)
    assert model.calls == 3


async def test_each_run_has_only_current_task_context(vote_task, speech_task):
    model = FakeModel([{"text": "天气变化时会带着。"}, {"target": 3}])
    player = AgnoPlayer(model)
    await player.answer(replace(speech_task, instruction="SESSION_A_PRIVATE"))
    await player.answer(
        replace(vote_task, instruction="SESSION_B_PRIVATE", upstream="SECRET_SIMULTANEOUS_VOTE")
    )
    assert "SESSION_A_PRIVATE" not in model.prompts[1]
    assert "SECRET_SIMULTANEOUS_VOTE" not in model.prompts[1]


async def test_model_call_is_cancellable(vote_task):
    started = asyncio.Event()

    async def hang(prompt, calls):
        started.set()
        await asyncio.Event().wait()

    work = asyncio.create_task(AgnoPlayer(FakeModel(hang)).answer(vote_task))
    await asyncio.wait_for(started.wait(), 1)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work


async def test_vote_start_uses_no_model(speech_task):
    def forbidden(prompt, calls):
        pytest.fail("Readiness acknowledgement must not invoke inference")

    answer = await AgnoPlayer(FakeModel(forbidden)).answer(replace(speech_task, kind="ready"))
    assert answer.text == READY_TEXT and answer.requests == 0


async def test_eulogy_supplies_only_its_session_private_identity_to_model(speech_task):
    model = FakeModel([{"text": "祝大家好运。"}])
    task = replace(speech_task, kind="eulogy", instruction="你被投出局了，请说一句遗言。")
    answer = await AgnoPlayer(model).answer(task)
    assert answer.text == "祝大家好运。"
    context = json.loads(model.prompts[0].split("\n")[-1])
    assert context["private_context"] == {"seat": 2, "word": "雨伞"}
