from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import pytest
from agno.metrics import MessageMetrics
from agno.models.base import Model
from agno.models.response import ModelResponse

from agno_undercover_player.domain import PlayerTask


class FakeModel(Model):
    """Scripted Agno model: returns queued contents, records every prompt.

    ``script`` items are dicts (JSON-encoded as the structured output), raw
    strings, or callables receiving the recorded messages and returning either.
    No network or external model is involved.
    """

    def __init__(self, script: list | Callable):
        super().__init__(
            id="fake-model",
            name="Fake",
            provider="test",
            supports_native_structured_outputs=True,
        )
        self.script = script
        self.prompts: list[str] = []
        self.calls = 0

    async def ainvoke(self, *args, **kwargs) -> ModelResponse:
        messages = kwargs.get("messages") or []
        prompt = "\n".join(str(getattr(m, "content", "")) for m in messages)
        self.prompts.append(prompt)
        self.calls += 1
        if callable(self.script):
            item = self.script(prompt, self.calls)
        else:
            item = self.script[min(self.calls - 1, len(self.script) - 1)]
        if asyncio.iscoroutine(item):
            item = await item
        content = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return ModelResponse(
            role="assistant",
            content=content,
            response_usage=MessageMetrics(input_tokens=5, output_tokens=3),
        )

    def invoke(self, *args, **kwargs):
        raise NotImplementedError

    def invoke_stream(self, *args, **kwargs):
        raise NotImplementedError

    async def ainvoke_stream(self, *args, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover

    def _parse_provider_response(self, *args, **kwargs):
        raise NotImplementedError

    def _parse_provider_response_delta(self, *args, **kwargs):
        raise NotImplementedError


@pytest.fixture
def vote_task():
    return PlayerTask(
        "vote",
        "vote_2",
        "你是2号，词是【雨伞】。可以投：1号、3号；",
        '{"history": []}',
        "",
        2,
        "雨伞",
        10,
        (1, 3),
        False,
    )


@pytest.fixture
def speech_task():
    return PlayerTask(
        "speech",
        "speak_2",
        "你是2号，你的词是【雨伞】。输出一句话。",
        '{"history": []}',
        "(none)",
        2,
        "雨伞",
        25,
    )


def node_prompt(node="speak_2", instruction=None, input_data=None, upstream="(none)"):
    if instruction is None:
        instruction = "你是2号，你的词是【雨伞】。第1轮发言。输出一句话，不超过25字。"
    return (
        f"[State Machine Task]\nnode_id: {node}\ndisplay_name: 玩家任务\n\n"
        f"[Input]\n{json.dumps(input_data or {}, ensure_ascii=False)}\n\n"
        f"[Upstream Outputs]\n{upstream}\n\n[Instruction]\n{instruction}"
    )


def send_frame(request_id="send", session="g:a", text=None, **params):
    return {
        "type": "req",
        "id": request_id,
        "method": "chat.send",
        "params": {
            "session_key": session,
            "bcs_session_id": session,
            "message": {"content": [{"type": "text", "text": text or node_prompt()}]},
            **params,
        },
    }
