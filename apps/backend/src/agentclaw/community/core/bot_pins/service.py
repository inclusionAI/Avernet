"""Policy for user-level Bot pins: scope vocabulary and the per-list ceiling."""

from __future__ import annotations

import re

from injector import inject

from agentclaw.community.core.bot_pins.errors import (
    BotPinBotInvalidError,
    BotPinScopeInvalidError,
)
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.core.bot_pins.repository.protocol import (
    BotPinRepositoryProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env

#: Conversation groups and per-space management lists count independently.
MAX_BOT_PINS_PER_SCOPE = 5

_SCOPE_PATTERN = re.compile(
    r"^(?:conversation:(?:managed|team|friend)|space:[1-9][0-9]{0,19})$"
)


def normalize_bot_pin_scope(scope: str) -> str:
    """Trim and validate one pin scope, raising on anything unsupported."""
    normalized = (scope or "").strip()
    if not _SCOPE_PATTERN.fullmatch(normalized):
        raise BotPinScopeInvalidError(scope)
    return normalized


class BotPinService:
    @inject
    def __init__(self, repository: BotPinRepositoryProtocol) -> None:
        self._repository = repository
        self._env_provider = get_current_env

    def list_pins(self, *, user_id: str, scope: str) -> list[BotPinRecord]:
        return self._repository.list_pins(
            user_id=user_id,
            scope=normalize_bot_pin_scope(scope),
            env=self._env_provider(),
        )

    def set_pin(
        self, *, user_id: str, scope: str, bot_id: str, pinned: bool
    ) -> BotPinRecord | None:
        normalized_scope = normalize_bot_pin_scope(scope)
        normalized_bot_id = (bot_id or "").strip()
        if not normalized_bot_id:
            raise BotPinBotInvalidError(bot_id)
        return self._repository.set_pin(
            user_id=user_id,
            scope=normalized_scope,
            bot_id=normalized_bot_id,
            pinned=bool(pinned),
            env=self._env_provider(),
            max_pins=MAX_BOT_PINS_PER_SCOPE,
        )
