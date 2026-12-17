from __future__ import annotations

import json

import pytest
from smolagents.models import (
    ChatMessage,
    ChatMessageToolCall,
    ChatMessageToolCallFunction,
    MessageRole,
    Model,
    TokenUsage,
)

from smolagents_player.domain import PlayerTask


def make_final_message(answer, *, call_id="call-1") -> ChatMessage:
    return ChatMessage(
        role=MessageRole.ASSISTANT,
        content=None,
        tool_calls=[
            ChatMessageToolCall(
                id=call_id,
                type="function",
                function=ChatMessageToolCallFunction(
                    name="final_answer", arguments={"answer": answer}
                ),
            )
        ],
        token_usage=TokenUsage(input_tokens=3, output_tokens=2),
    )


class ScriptedModel(Model):
    """Deterministic smolagents Model test double; records prompts and tool-call attempts."""

    def __init__(self, responses=(), *, block=None, started=None):
        super().__init__(model_id="scripted-model")
        self.responses = list(responses)
        self.block = block
        self.started = started
        self.calls = 0
        self.messages = []

    def generate(self, messages, **kwargs):
        self.messages.append(messages)
        if self.started is not None:
            self.started.set()
        if self.block is not None:
            self.block.wait(timeout=5)
        self.calls += 1
        if not self.responses:
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content="unvalidated fallback",
                token_usage=TokenUsage(input_tokens=1, output_tokens=1),
            )
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, ChatMessage):
            return response
        if callable(response):
            response = response(messages, self.calls)
        return make_final_message(response, call_id=f"call-{self.calls}")


class CallableModel(Model):
    """Wrap a plain generate callable as a smolagents Model."""

    def __init__(self, generate, *, call_id_prefix="call"):
        super().__init__(model_id="callable-model")
        self._generate = generate
        self.calls = 0
        self.messages = []
        self.call_id_prefix = call_id_prefix

    def generate(self, messages, **kwargs):
        self.messages.append(messages)
        self.calls += 1
        response = self._generate(messages, **kwargs)
        if isinstance(response, ChatMessage):
            return response
        if isinstance(response, BaseException):
            raise response
        return make_final_message(response, call_id=f"{self.call_id_prefix}-{self.calls}")


def message_text(message) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return ""


def user_prompt_from_messages(messages) -> dict:
    text = next(message_text(message) for message in messages if message.role == MessageRole.USER)
    return json.loads(text.removeprefix("New task:\n"))


def user_prompt(model, index: int = 0) -> dict:
    return user_prompt_from_messages(model.messages[index])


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
