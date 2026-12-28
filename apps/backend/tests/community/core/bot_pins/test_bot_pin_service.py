"""Unit coverage for Bot pin scope vocabulary and the per-list ceiling."""

from __future__ import annotations

import pytest

from agentclaw.community.core.bot_pins.errors import (
    BotPinBotInvalidError,
    BotPinLimitExceededError,
    BotPinScopeInvalidError,
)
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.core.bot_pins.service import (
    MAX_BOT_PINS_PER_SCOPE,
    BotPinService,
    normalize_bot_pin_scope,
)


class _Repo:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], list[str]] = {}
        self.calls: list[dict] = []

    def list_pins(self, *, user_id: str, scope: str, env: str):
        self.calls.append({"op": "list", "user_id": user_id, "scope": scope, "env": env})
        return [
            BotPinRecord(
                id=index + 1,
                user_id=user_id,
                scope=scope,
                bot_id=bot_id,
                sort_order=index,
                env=env,
            )
            for index, bot_id in enumerate(self.rows.get((user_id, scope), []))
        ]

    def set_pin(self, *, user_id, scope, bot_id, pinned, env, max_pins):
        self.calls.append(
            {
                "op": "set",
                "user_id": user_id,
                "scope": scope,
                "bot_id": bot_id,
                "pinned": pinned,
                "env": env,
                "max_pins": max_pins,
            }
        )
        key = (user_id, scope)
        bots = self.rows.setdefault(key, [])
        if not pinned:
            if bot_id in bots:
                bots.remove(bot_id)
            return None
        if bot_id in bots:
            return BotPinRecord(
                id=1,
                user_id=user_id,
                scope=scope,
                bot_id=bot_id,
                sort_order=bots.index(bot_id),
                env=env,
            )
        if len(bots) >= max_pins:
            raise BotPinLimitExceededError(scope, max_pins)
        bots.append(bot_id)
        return BotPinRecord(
            id=len(bots),
            user_id=user_id,
            scope=scope,
            bot_id=bot_id,
            sort_order=len(bots) - 1,
            env=env,
        )


def _service(repo: _Repo) -> BotPinService:
    service = BotPinService(repo)
    service._env_provider = lambda: "dev"
    return service


@pytest.mark.parametrize(
    "scope",
    [
        "conversation:managed",
        "conversation:team",
        "conversation:friend",
        "space:1",
        "space:9876543210",
    ],
)
def test_supported_scopes_are_trimmed(scope):
    assert normalize_bot_pin_scope(f"  {scope}  ") == scope


@pytest.mark.parametrize(
    "scope",
    ["", "managed", "conversation:", "space:", "space:0", "space:-1", "space:abc", "other:x"],
)
def test_unknown_scopes_are_rejected(scope):
    with pytest.raises(BotPinScopeInvalidError):
        normalize_bot_pin_scope(scope)


def test_every_scope_has_its_own_five_pin_ceiling():
    repo = _Repo()
    service = _service(repo)

    for index in range(MAX_BOT_PINS_PER_SCOPE):
        service.set_pin(
            user_id="u1",
            scope="conversation:managed",
            bot_id=f"managed-{index}",
            pinned=True,
        )

    with pytest.raises(BotPinLimitExceededError):
        service.set_pin(
            user_id="u1",
            scope="conversation:managed",
            bot_id="managed-sixth",
            pinned=True,
        )

    # The team list is independent: the managed list being full does not block it.
    service.set_pin(
        user_id="u1",
        scope="conversation:team",
        bot_id="team-first",
        pinned=True,
    )
    assert repo.rows[("u1", "conversation:team")] == ["team-first"]


def test_pin_and_unpin_are_idempotent():
    repo = _Repo()
    service = _service(repo)

    first = service.set_pin(
        user_id="u1", scope="space:7", bot_id="b1", pinned=True
    )
    again = service.set_pin(
        user_id="u1", scope="space:7", bot_id="b1", pinned=True
    )
    assert first is not None and again is not None
    assert len(repo.rows[("u1", "space:7")]) == 1

    assert service.set_pin(
        user_id="u1", scope="space:7", bot_id="b1", pinned=False
    ) is None
    assert service.set_pin(
        user_id="u1", scope="space:7", bot_id="b1", pinned=False
    ) is None
    assert repo.rows[("u1", "space:7")] == []


def test_blank_bot_id_is_rejected():
    with pytest.raises(BotPinBotInvalidError):
        _service(_Repo()).set_pin(
            user_id="u1", scope="space:7", bot_id="  ", pinned=True
        )
