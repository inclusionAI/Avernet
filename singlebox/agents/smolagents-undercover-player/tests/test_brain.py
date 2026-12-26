from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace

import pytest
from conftest import ScriptedModel, user_prompt

from smolagents_player.brain import SmolagentsPlayer
from smolagents_player.domain import READY_TEXT


@pytest.mark.parametrize("invalid", [None, 2, 99, True, "3", "我投2号", "我投99号", "我弃权"])
async def test_framework_repairs_invalid_vote(invalid, vote_task):
    model = ScriptedModel([invalid, "我投3号"])
    answer = await SmolagentsPlayer(model).answer(vote_task)
    assert answer.text == "我投3号"
    assert model.calls == answer.requests == 2
    assert "validate_vote" in str(model.messages[1])


@pytest.mark.parametrize(
    "invalid", ["雨伞很好用。", "下雨时把伞打开。", "长" * 26, "甲\n乙", "", " 好 "]
)
async def test_framework_repairs_speech_before_publication(invalid, speech_task):
    model = ScriptedModel([invalid, "天气变化时会带着。"])
    answer = await SmolagentsPlayer(model).answer(speech_task)
    assert answer.text == "天气变化时会带着。"
    assert answer.requests == model.calls == 2
    assert "validate_speech" in str(model.messages[1])


async def test_retry_budget_has_no_rule_fallback(vote_task):
    model = ScriptedModel(["bad ballot", "还是坏的", "仍然坏"])
    with pytest.raises(RuntimeError, match="validated final answer"):
        await SmolagentsPlayer(model, max_requests=3).answer(vote_task)
    assert model.calls >= 3


async def test_sessions_are_isolated_in_framework_memory(vote_task, speech_task):
    model = ScriptedModel(["天气变化时会带着。", "我投3号"])
    player = SmolagentsPlayer(model)
    await player.answer(replace(speech_task, instruction="SESSION_A_PRIVATE"))
    await player.answer(
        replace(vote_task, instruction="SESSION_B_PRIVATE", upstream="SECRET_SIMULTANEOUS_VOTE")
    )
    second_context = user_prompt(model, 1)
    assert second_context["instruction"] == "SESSION_B_PRIVATE"
    assert "SESSION_A_PRIVATE" not in str(model.messages[1])
    assert "SECRET_SIMULTANEOUS_VOTE" not in str(model.messages[1])
    assert second_context["task_kind"] == "vote"


async def test_real_framework_call_is_cancellable(vote_task):
    started, release = threading.Event(), threading.Event()
    model = ScriptedModel(["我投3号"], block=release, started=started)
    work = asyncio.create_task(SmolagentsPlayer(model).answer(vote_task))
    assert await asyncio.to_thread(started.wait, 2)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    release.set()
    # The late worker result is ignored by the cancelled future; loop remains responsive.
    await asyncio.sleep(0.05)


async def test_vote_start_uses_no_model(speech_task):
    model = ScriptedModel([])
    answer = await SmolagentsPlayer(model).answer(replace(speech_task, kind="ready"))
    assert answer.text == READY_TEXT and answer.requests == 0
    assert model.calls == 0


async def test_eulogy_supplies_only_its_session_private_identity_to_model(speech_task):
    model = ScriptedModel(["祝大家好运。"])
    task = replace(speech_task, kind="eulogy", instruction="你被投出局了，请说一句遗言。")
    answer = await SmolagentsPlayer(model).answer(task)
    context = user_prompt(model)
    assert context["private_context"] == {"seat": 2, "word": "雨伞"}
    assert answer.text == "祝大家好运。"


async def test_framework_usage_is_reported(vote_task):
    model = ScriptedModel(["bad", "我投3号"])
    answer = await SmolagentsPlayer(model).answer(vote_task)
    assert answer.input_tokens == 6 and answer.output_tokens == 4


async def test_model_exception_is_propagated(vote_task):
    model = ScriptedModel([RuntimeError("provider down")])
    with pytest.raises(Exception, match="provider down"):
        await SmolagentsPlayer(model).answer(vote_task)


@pytest.mark.parametrize("ballot,expect", [("我投3号", 3), ("我弃权", None)])
async def test_valid_ballots_are_published_verbatim(ballot, expect, vote_task):
    task = replace(vote_task, allow_abstain=True)
    model = ScriptedModel([ballot])
    answer = await SmolagentsPlayer(model).answer(task)
    assert answer.text == ballot
    assert (expect is None) == (answer.text == "我弃权")


async def test_context_is_utf8_json_for_model(speech_task):
    model = ScriptedModel(["天气变化时会带着。"])
    public_input = json.dumps({"x": "中文"})
    await SmolagentsPlayer(model).answer(replace(speech_task, public_input=public_input))
    context = user_prompt(model)
    assert context["instruction"] == speech_task.instruction
    assert json.loads(context["public_input"]) == {"x": "中文"}
