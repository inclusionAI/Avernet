"""User-level Bot pin preferences shared by the conversation and workshop lists."""

from .errors import (
    BotPinBotInvalidError,
    BotPinBotNotFoundError,
    BotPinLimitExceededError,
    BotPinScopeInvalidError,
)
from .models import BotPinRecord
from .service import MAX_BOT_PINS_PER_SCOPE, normalize_bot_pin_scope

__all__ = [
    "BotPinBotNotFoundError",
    "BotPinBotInvalidError",
    "BotPinLimitExceededError",
    "BotPinRecord",
    "BotPinScopeInvalidError",
    "MAX_BOT_PINS_PER_SCOPE",
    "normalize_bot_pin_scope",
]
