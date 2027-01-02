"""Envelope mappings for the user-level Bot pin preference contract."""

from __future__ import annotations

from agentclaw.community.core.bot_pins.errors import (
    BotPinBotInvalidError,
    BotPinBotNotFoundError,
    BotPinLimitExceededError,
    BotPinScopeInvalidError,
)

BOT_PIN_ENVELOPE_ERRORS: dict[type[Exception], tuple[int, str]] = {
    BotPinBotNotFoundError: (404, "Not found"),
    BotPinBotInvalidError: (400, "Invalid Bot pin target"),
    BotPinScopeInvalidError: (400, "Invalid Bot pin scope"),
    BotPinLimitExceededError: (409, "Bot pin limit reached"),
}
