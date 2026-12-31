import asyncio
import json
from uuid import uuid4

import dspy
import pytest
from conftest import prompt
from dspy.utils import DummyLM

from dspy_player.config import endpoint as validate_url
from dspy_player.config import load_settings
from dspy_player.domain import violation
from dspy_player.engine import DSPyPlayer, create_lm
from dspy_player.tasks import parse_task


def completion(text):
    return f"[[ ## answer ## ]]\n{text}\n\n[[ ## completed ## ]]"


async def test_openai_compatible_chat_and_dspy_context_isolation(endpoint, caplog):
    settings, requests, replies = endpoint
    replies.extend(
        ["malformed", completion("折叠伞"), completion("平时总在门边。"), completion("我投1号")]
    )
    lm = create_lm(settings)
    player = DSPyPlayer(lm)
    original_trace = list(dspy.settings.trace)
    assert await player.answer(parse_task(prompt(upstream="前序特有内容"))) == "平时总在门边。"
    history = [{"round": 1, "speeches": [{"seat": 1, "text": "公开线索", "secret": "禁止字段"}]}]
    vote = prompt(
        "vote_2",
        word="红苹果",
        upstream="投票上游",
        data={"history": history, "voteHistory": ["未授权票面"], "private": "其他隐私"},
    )
    assert await player.answer(parse_task(vote)) == "我投1号"
    assert len(requests) == 4
    for path, body, authenticated in requests:
        assert path == "/v1/chat/completions"
        assert authenticated and body["model"] == "deepseek/demo"
        assert "tools" not in body and "functions" not in body
    assert "前序特有内容" in json.dumps(requests[0][1], ensure_ascii=False)
    assert "不得透露" in json.dumps(requests[2][1], ensure_ascii=False)
    final = json.dumps(requests[-1][1], ensure_ascii=False)
    assert "公开线索" in final and "红苹果" in final
    for private in (
        "投票上游",
        "禁止字段",
        "未授权票面",
        "其他隐私",
        "前序特有内容",
        "折叠伞",
        "平时总在门边",
    ):
        assert private not in final
        assert private not in caplog.text
    assert settings.api_key not in caplog.text
    assert not lm.history and not lm.cache and dspy.settings.trace == original_trace


async def test_malformed_output_has_no_hidden_extra_requests(endpoint):
    settings, requests, _ = endpoint
    with pytest.raises(ValueError, match="three attempts"):
        await DSPyPlayer(create_lm(settings)).answer(parse_task(prompt()))
    assert len(requests) == 3


@pytest.mark.parametrize(
    "bad",
    [
        "",
        " 线索",
        "前\n后",
        "前\r后",
        "前\u2028后",
        "前\x00后",
        "话" * 26,
        "折叠伞",
        "折叠的",
        "叠伞",
        "折起来伞又叠好",
        "一句。第二句。",
        "发言：方便",
    ],
)
def test_unsafe_speech(bad):
    assert violation(parse_task(prompt()), bad)


@pytest.mark.parametrize(
    "bad",
    [
        "我投0号",
        "我投2号",
        "我投3号。",
        "我投十号",
        "我投01号",
        "我投１号",
        "我弃权。",
        "选1号",
        "我投1号，理由",
        "我投1号\n",
        "我投4号",
        "我弃权",
    ],
)
def test_strict_pk_ballot(bad):
    assert violation(parse_task(prompt("vote_2", pk=True)), bad)


async def test_bounded_correction_and_pass_through_without_model():
    player = DSPyPlayer(DummyLM([{"answer": "我投2号"}, {"answer": "我投1号"}]))
    assert (
        await player.answer(parse_task(prompt("vote_start")))
        == "投票开始，请大家投出一票，等待主持人公布结果。"
    )
    assert await player.answer(parse_task(prompt("vote_2"))) == "我投1号"
    task = parse_task(prompt("vote_2", data={"alive": ["2号 乙", "3号 丙"]}))
    assert task.candidates == (3,)
    assert violation(task, "我投1号")
    assert violation(task, "我弃权") is None
    assert not violation(parse_task(prompt()), "字" * 25)


@pytest.mark.parametrize("variable", ["DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ZENMUX_API_KEY"])
def test_environment_is_explicit_and_secret_safe(monkeypatch, variable):
    for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ZENMUX_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://model.invalid/v1/")
    monkeypatch.setenv("OPENAI_MODEL", "openai/demo")
    monkeypatch.setenv("BCS_URL", "https://bcn.invalid/")
    with pytest.raises(ValueError):
        load_settings()
    value = uuid4().hex
    monkeypatch.setenv(variable, value)
    config = load_settings()
    assert config.api_key == value and value not in repr(config)
    assert config.socket_url == "wss://bcn.invalid/ws/bot"
    assert config.base_url == "https://model.invalid/v1" and config.model == "demo"


@pytest.mark.parametrize(
    "value",
    [
        "http://remote.invalid",
        "ws://localhost",
        "https://user@host",
        "https://host/#frag",
        "https://host?t=1",
        "http://localhost:99999",
    ],
)
def test_unsafe_endpoints_rejected(value):
    with pytest.raises(ValueError):
        validate_url(value)


async def test_cancellation_stops_further_corrections_even_if_provider_swallows_it():
    started = asyncio.Event()

    class InterruptedLM(DummyLM):
        calls = 0

        async def acall(self, *args, **kwargs):
            self.calls += 1
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return await super().acall(*args, **kwargs)

    lm = InterruptedLM([{"answer": "折叠伞"}])
    work = asyncio.create_task(DSPyPlayer(lm).answer(parse_task(prompt())))
    await asyncio.wait_for(started.wait(), 2)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(2):
            await work
    assert lm.calls == 1


def test_no_abstention_when_normal_vote_has_usable_clue_and_target():
    history = [{"round": 1, "speeches": [{"seat": 1, "text": "看天决定带不带。"}]}]
    task = parse_task(prompt("vote_2", data={"history": history}))
    assert not task.abstain and violation(task, "我弃权")
