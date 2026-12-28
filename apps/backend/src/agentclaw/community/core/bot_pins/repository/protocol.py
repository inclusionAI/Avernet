"""Persistence contract for user-level Bot pins."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.bot_pins.models import BotPinRecord


@runtime_checkable
class BotPinRepositoryProtocol(Protocol):
    @abstractmethod
    def list_pins(
        self, *, user_id: str, scope: str, env: str
    ) -> list[BotPinRecord]: ...

    @abstractmethod
    def set_pin(
        self,
        *,
        user_id: str,
        scope: str,
        bot_id: str,
        pinned: bool,
        env: str,
        max_pins: int,
    ) -> BotPinRecord | None:
        """Create or delete one pin; raises ``BotPinLimitExceededError`` on overflow."""
