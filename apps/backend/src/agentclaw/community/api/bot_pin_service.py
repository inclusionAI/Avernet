"""Public application contract for user-level Bot pins."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.bot_pins.models import BotPinRecord


@runtime_checkable
class BotPinServiceProtocol(Protocol):
    @abstractmethod
    def list_pins(self, *, user_id: str, scope: str) -> list[BotPinRecord]: ...

    @abstractmethod
    def set_pin(
        self, *, user_id: str, scope: str, bot_id: str, pinned: bool
    ) -> BotPinRecord | None: ...
