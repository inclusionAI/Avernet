"""``/openapi/v1/bots/pins`` — the caller's persisted Bot pin preferences.

Pins are a per-user display preference, never a grant: the contract only
stores which Bot of a given list the caller wants first. Conversation groups
(``conversation:managed`` / ``conversation:team`` / ``conversation:friend``)
and each Bot-management space (``space:<space_id>``) keep independent lists,
and each list accepts at most ``MAX_BOT_PINS_PER_SCOPE`` entries.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import BotIdPath, Envelope
from agentclaw.community.adapters.http.openapi_v1.principal import (
    UserIdDep,
    refuse_app_only_caller,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.bot_pin_service import BotPinServiceProtocol
from agentclaw.community.core.bot_pins.errors import BotPinBotNotFoundError
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.core.bot_pins.service import (
    MAX_BOT_PINS_PER_SCOPE,
    normalize_bot_pin_scope,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.di import Injected

router = APIRouter(
    prefix="/openapi/v1/bots/pins",
    tags=["Bots"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)


class BotPinItem(BaseModel):
    """One persisted pin inside an independent Bot pin list."""

    bot_id: str = Field(description="The pinned Bot identifier.", examples=["bot-1"])
    scope: str = Field(
        description="The independent pin list this entry belongs to.",
        examples=["conversation:managed", "space:12"],
    )
    sort_order: int = Field(
        description="Ascending order inside the pin list; lower comes first.",
    )
    gmt_modified: datetime | None = Field(
        default=None,
        description="Last time this pin was written.",
    )


class BotPinList(BaseModel):
    """The caller's pins for one independent list, in display order."""

    scope: str = Field(description="The queried pin list.")
    max_pins: int = Field(
        description="The ceiling for this list; enforced by the write endpoint."
    )
    items: list[BotPinItem] = Field(
        description="Pinned Bots in display order; unknown Bot ids are omitted by clients.",
    )


class BotPinUpdate(BaseModel):
    """Request to pin or unpin one Bot in exactly one independent list."""

    scope: str = Field(
        description=(
            "Pin list to change: conversation:managed|team|friend, or "
            "space:<space_id> for the Bot management page."
        ),
        examples=["conversation:managed"],
    )
    pinned: bool = Field(
        default=True,
        description="True pins the Bot; false removes the pin (idempotent either way).",
    )


class BotPinState(BaseModel):
    """The resulting state after an idempotent pin or unpin."""

    bot_id: str = Field(description="The Bot the update addressed.")
    scope: str = Field(description="The pin list that was changed.")
    pinned: bool = Field(description="Resulting pin state.")
    sort_order: int | None = Field(
        default=None,
        description="Display order when pinned; null when the pin was removed.",
    )


def _to_item(record: BotPinRecord) -> BotPinItem:
    return BotPinItem(
        bot_id=record.bot_id,
        scope=record.scope,
        sort_order=record.sort_order,
        gmt_modified=record.gmt_modified,
    )


@router.get("", response_model=Envelope[BotPinList])
@envelope_errors
async def list_bot_pins(
    request: Request,
    user_id: UserIdDep,
    scope: Annotated[
        str,
        Query(
            description=(
                "Pin list to read: conversation:managed|team|friend, or "
                "space:<space_id>."
            ),
            examples=["conversation:managed"],
        ),
    ],
    pins: BotPinServiceProtocol = Injected(BotPinServiceProtocol),
    bot_repo: BotRepository = Injected(BotRepository),
) -> Envelope[BotPinList]:
    """Return the caller's pins for one independent list, in display order."""
    normalized_scope = normalize_bot_pin_scope(scope)
    records = await asyncio.to_thread(
        pins.list_pins, user_id=user_id, scope=normalized_scope
    )
    # Self-heal pins for Bots that no longer exist/are no longer visible: they
    # would otherwise occupy the five-entry ceiling with no row to click.
    visible_records: list[BotPinRecord] = []
    for record in records:
        if await _bot_is_visible(
            bot_repo, user_id=user_id, bot_id=record.bot_id, scope=normalized_scope
        ):
            visible_records.append(record)
        else:
            await asyncio.to_thread(
                pins.set_pin,
                user_id=user_id,
                scope=normalized_scope,
                bot_id=record.bot_id,
                pinned=False,
            )
    return envelope(
        BotPinList(
            scope=normalized_scope,
            max_pins=MAX_BOT_PINS_PER_SCOPE,
            items=[_to_item(record) for record in visible_records],
        ),
        request,
    )


@router.put("/{bot_id}", response_model=Envelope[BotPinState])
@envelope_errors
async def set_bot_pin(
    request: Request,
    bot_id: BotIdPath,
    body: BotPinUpdate,
    user_id: UserIdDep,
    pins: BotPinServiceProtocol = Injected(BotPinServiceProtocol),
    bot_repo: BotRepository = Injected(BotRepository),
) -> Envelope[BotPinState]:
    """Pin or unpin one Bot in exactly one list.

    Idempotent: pinning an already-pinned Bot and unpinning an absent pin both
    return the resulting state. The fifth entry of a list is the last one; a
    sixth raises a 409 until the caller removes an existing pin.
    """
    normalized_scope = normalize_bot_pin_scope(body.scope)
    # Unpin is always allowed: deleting a preference must remain possible even
    # after the Bot was deleted or lost visibility, or its stale row would keep
    # consuming the caller's five-entry ceiling forever.
    if body.pinned:
        await _assert_visible_bot(
            bot_repo, user_id=user_id, bot_id=bot_id, scope=normalized_scope
        )
    record = await asyncio.to_thread(
        pins.set_pin,
        user_id=user_id,
        scope=normalized_scope,
        bot_id=bot_id,
        pinned=body.pinned,
    )
    return envelope(
        BotPinState(
            bot_id=bot_id,
            scope=normalized_scope,
            pinned=record is not None,
            sort_order=record.sort_order if record is not None else None,
        ),
        request,
    )


async def _assert_visible_bot(
    bot_repo: BotRepository, *, user_id: str, bot_id: str, scope: str
) -> None:
    """Require the Bot to exist; the managed group also requires ownership.

    The pin itself grants nothing, but naming a real Bot keeps rows meaningful
    and makes the managed-list management story explicit: only the owner can
    pin their own Bot there. Team/friend lists legitimately pin Bots the caller
    does not own, so those only require the Bot to be visible in the tenant.
    """
    if not await _bot_is_visible(
        bot_repo, user_id=user_id, bot_id=bot_id, scope=scope
    ):
        raise BotPinBotNotFoundError(bot_id)


async def _bot_is_visible(
    bot_repo: BotRepository, *, user_id: str, bot_id: str, scope: str
) -> bool:
    if scope == "conversation:managed":
        row = await asyncio.to_thread(
            bot_repo.get_by_id_and_owner, bot_id, user_id
        )
    else:
        row = await asyncio.to_thread(bot_repo.get_by_id, bot_id)
    return row is not None
