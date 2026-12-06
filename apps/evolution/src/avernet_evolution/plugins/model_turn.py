"""One deterministic request/reply per isolated plugin invocation, no network client."""

import hashlib
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from avernet_evolution.core.evolution_strategy.models import Completion


class TurnMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "system"]
    content: str = Field(min_length=1, max_length=20000)


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    messages: list[TurnMessage] = Field(min_length=1, max_length=2)
    max_tokens: int = Field(ge=1, le=512)

    def digest(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class TurnNeeded(Exception):
    def __init__(self, turn):
        self.turn = turn


class SandboxModels:
    def __init__(self, reply):
        self.reply = reply
        self.used = False

    async def complete(self, *, messages, model=None, max_tokens=512):
        if model is not None or self.used:
            raise ValueError("only one pinned model call is permitted")
        self.used = True
        turn = Turn(messages=messages, max_tokens=max_tokens)
        if self.reply is None:
            raise TurnNeeded(turn)
        if self.reply["request"] != turn.digest():
            raise ValueError("model reply does not match request")
        return Completion(self.reply["text"], self.reply["model"], self.reply["cost_ceiling"])


# Evaluation SPI factories take no arguments; the runner binds this for one assignment only.
models: ContextVar[SandboxModels] = ContextVar("models")
