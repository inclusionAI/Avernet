"""DI bindings for the user-level Bot pin preference contract."""

from __future__ import annotations

from injector import Binder, Module, singleton

from agentclaw.community.api.bot_pin_service import BotPinServiceProtocol
from agentclaw.community.core.bot_pins.repository.protocol import (
    BotPinRepositoryProtocol,
)
from agentclaw.community.core.bot_pins.repository.sql import BotPinRepository
from agentclaw.community.core.bot_pins.service import BotPinService


class BotPinModule(Module):
    def configure(self, binder: Binder) -> None:
        binder.bind(
            BotPinRepositoryProtocol, to=BotPinRepository, scope=singleton
        )
        binder.bind(BotPinServiceProtocol, to=BotPinService, scope=singleton)
