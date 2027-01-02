"""Errors raised by the user-level Bot pin preference contract."""

from __future__ import annotations


class BotPinScopeInvalidError(ValueError):
    """The requested pin scope is not one of the supported list scopes."""

    def __init__(self, scope: str) -> None:
        self.scope = scope
        super().__init__(f"unsupported bot pin scope: {scope!r}")


class BotPinLimitExceededError(ValueError):
    """A scope already holds the maximum number of pinned Bots."""

    def __init__(self, scope: str, limit: int) -> None:
        self.scope = scope
        self.limit = limit
        super().__init__(f"bot pin scope {scope!r} already holds {limit} pins")


class BotPinBotNotFoundError(LookupError):
    """The Bot does not exist in the caller's visible scope."""

    def __init__(self, bot_id: str) -> None:
        self.bot_id = bot_id
        super().__init__(f"bot not found: {bot_id!r}")


class BotPinBotInvalidError(ValueError):
    """The Bot identifier to pin is empty or malformed."""

    def __init__(self, bot_id: str) -> None:
        self.bot_id = bot_id
        super().__init__(f"invalid bot id for pin: {bot_id!r}")
