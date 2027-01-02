"""Endpoint-framework coverage for the user-level Bot pin contract."""

from __future__ import annotations

from agentclaw.community.api.bot_pin_service import BotPinServiceProtocol
from agentclaw.community.core.bot_pins.errors import BotPinLimitExceededError
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.core.repository.protocols.bot import BotRepository
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)
from tests.community.framework.di_seams import bind_method, bind_overrides
from tests.community.endpoints.todo_endpoint_support import (
    USER_ID as _USER,
    enable_public_auth,
    principal_headers,
)

_SCOPE = "conversation:managed"
_BOT = "bot-pin-framework-bot"
_HEADERS = principal_headers()


def _record() -> BotPinRecord:
    return BotPinRecord(
        id=1,
        user_id=_USER,
        scope=_SCOPE,
        bot_id=_BOT,
        sort_order=1,
        env="dev",
    )


def _seed_read(world) -> None:
    enable_public_auth(world)
    bind_overrides(
        world,
        BotPinServiceProtocol,
        {"list_pins": lambda self, *, user_id, scope: [_record()]},
    )
    bind_method(
        world,
        BotRepository,
        "get_by_id_and_owner",
        lambda self, bot_id, owner_id: {"bot_id": bot_id, "owner_id": owner_id},
    )


def _seed_write(world) -> None:
    enable_public_auth(world)
    bind_overrides(
        world,
        BotPinServiceProtocol,
        {
            "set_pin": lambda self, *, user_id, scope, bot_id, pinned: (
                _record() if pinned else None
            )
        },
    )
    bind_method(
        world,
        BotRepository,
        "get_by_id_and_owner",
        lambda self, bot_id, owner_id: {"bot_id": bot_id, "owner_id": owner_id},
    )


def _seed_limit(world) -> None:
    enable_public_auth(world)
    def _raise(self, *, user_id, scope, bot_id, pinned):
        raise BotPinLimitExceededError(scope, 5)

    bind_overrides(world, BotPinServiceProtocol, {"set_pin": _raise})
    bind_method(
        world,
        BotRepository,
        "get_by_id_and_owner",
        lambda self, bot_id, owner_id: {"bot_id": bot_id},
    )


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/pins",
    scenario="happy",
    input=CaseInput(
        query_params={"user_id": _USER, "scope": _SCOPE}, headers=_HEADERS
    ),
    seed=_seed_read,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"scope": _SCOPE, "max_pins": 5},
        },
    ),
)
def get_bot_pins_happy():
    """One independent pin list is returned in display order."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/pins",
    scenario="invalid_scope",
    input=CaseInput(
        query_params={"user_id": _USER, "scope": "other:x"}, headers=_HEADERS
    ),
    seed=enable_public_auth,
    expect=ExpectError(status=400),
)
def get_bot_pins_error():
    """An unknown list scope is refused before any read."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/pins/{bot_id}",
    scenario="happy",
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={"user_id": _USER},
        json_body={"scope": _SCOPE, "pinned": True},
        headers=_HEADERS,
    ),
    seed=_seed_write,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"bot_id": _BOT, "scope": _SCOPE, "pinned": True},
        },
    ),
)
def put_bot_pin_happy():
    """Pinning returns the resulting state for the addressed list."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/pins/{bot_id}",
    scenario="limit_reached",
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={"user_id": _USER},
        json_body={"scope": _SCOPE, "pinned": True},
        headers=_HEADERS,
    ),
    seed=_seed_limit,
    expect=ExpectError(status=409),
)
def put_bot_pin_error():
    """The sixth pin in a list is refused with a conflict."""
