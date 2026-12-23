"""Structured return model for AsyncChatClient.send_message()."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._chat_failure import ChatFailure


@dataclass(frozen=True, slots=True)
class ChatResult:
    """Result of a non-streaming AsyncChatClient.send_message() call.

    Terminal chat/agent/rate_limit/abort/disconnect failures are reported via
    ``failure`` rather than raised from the chat client, allowing domain
    services to translate them explicitly at the service boundary.
    """

    content: str = ""
    agent_payloads: list[dict[str, Any]] = field(default_factory=list)
    failure: ChatFailure | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None
