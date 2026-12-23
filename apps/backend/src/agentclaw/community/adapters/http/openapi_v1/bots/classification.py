"""Minimal, authenticated Bot classification for group participant routing."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import BotIdPath, Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    refuse_app_only_caller,
)
from agentclaw.community.api.bot_service import BotServiceProtocol
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
)
from agentclaw.community.di import Injected

#: Same id hygiene the metadata batch body applies: non-blank, bounded, trimmed.
ClassificationIdentifier = StringConstraints(strip_whitespace=True, min_length=1, max_length=255)


class BotClassification(BaseModel):
    """Allowlisted fields available before an owner/editor relationship exists.

    "stage" is the group-participant visibility of a service Bot — which of
    its runtimes is currently serving (draft/verify/online), a bare enum.
    A collaboration member reading the stage of a Bot already routed into
    their group learns no more than the routing snapshot the group detail
    already shows them; non-service Bots carry None. No publish id,
    version, or binding detail travels with the value.
    """

    bot_id: str = Field(description="The external Bot identifier.", examples=["bot-1"])
    bot_type: Literal["personal", "service", "desktop"] = Field(
        description=(
            "Bot type: personal for individual use, service for published stage routing, "
            "or desktop for a desktop-managed Bot."
        ),
        examples=["service"],
    )
    stage: Literal["draft", "verify", "online"] | None = Field(
        default=None,
        description=(
            "The runtime a service Bot is currently serving — draft (nothing "
            "published), verify (trial run), or online (formal run), by the same "
            "newest-record rule engine routing uses; null for non-service Bots."
        ),
        examples=["verify"],
    )


class BotClassificationQueryItem(BaseModel):
    """One bot to classify in the batch body."""

    bot_id: Annotated[str, ClassificationIdentifier] = Field(
        description="The external Bot identifier, as split from a composite actor id.",
    )
    entity_id: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=1024),
    ] = Field(
        default=None,
        description=(
            "Entity suffix of a composite Bot identity; omit for a unique Bot ID. "
            "Same addressing as the single classification endpoint."
        ),
        examples=["435979"],
    )


class BotClassificationQueries(BaseModel):
    """The batch classification body: at most 100 bots per request."""

    bots: list[BotClassificationQueryItem] = Field(
        min_length=1,
        max_length=100,
        description="Bots to classify; each entry mirrors the single endpoint's addressing.",
    )


class BotClassificationQueryResult(BotClassification):
    """One batch hit: the classification plus the addressing it answered to.

    "entity_id" is present only when the request named a composite identity;
    a bare bot-id entry answers null. Same allowlist as the single endpoint.
    """

    entity_id: str | None = Field(
        default=None,
        description="Echoed entity suffix when the request named a composite identity.",
        examples=["435979"],
    )


class BotClassificationList(BaseModel):
    """Bounded, non-paged batch result; map by identifier, never by order."""

    items: list[BotClassificationQueryResult] = Field(
        description="Classifications found in the request; unknown identifiers are omitted.",
    )


router = APIRouter(
    prefix="/openapi/v1/bots",
    tags=["Bots"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(refuse_app_only_caller)],
)


@router.get("/{bot_id}/classification", response_model=Envelope[BotClassification])
@envelope_errors
async def get_bot_classification(
    request: Request,
    bot_id: BotIdPath,
    entity_id: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=1024,
            description="Entity suffix of a composite Bot identity; omit for a unique Bot ID.",
            examples=["owner-1"],
        ),
    ] = None,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
):
    """Read only Bot ID/type/stage, without requiring owner or collaborator access.

    Composite BCS actor IDs are split by the caller: Bot ID in the path and
    entity suffix in the optional query. Omission uses the unique Bot lookup.
    A signed, authenticated user is required; only tenant-local records are read.

    "stage" stays inside the classification allowlist deliberately: it is a
    bare enum naming which runtime a service Bot currently serves — weaker
    than the routing tags a group detail already shows a member — and it
    carries no publish id, version, owner, runtime, or credential fields.
    Non-service Bots answer null.
    """
    result = bot_service.get_bot_classification(bot_id, entity_id=entity_id)
    if result is None:
        raise BotNotFoundError("Bot classification was not found")
    return envelope(BotClassification.model_validate(result), request)


@router.post(
    "/classifications/queries",
    response_model=Envelope[BotClassificationList],
)
@envelope_errors
async def query_bot_classifications(
    request: Request,
    body: BotClassificationQueries,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
):
    """Classify a bounded batch of Bots on the single endpoint's terms.

    One member list reads one panel's worth of Bots at once: each entry
    mirrors the single classification endpoint's addressing (bot_id plus
    optional entity_id, as split from composite actor ids), and the same
    signed-user, tenant-local, no-owner-permission rules apply. Entries are
    de-duplicated; unknown identifiers are omitted, so a caller maps by
    identifier, never by position. The stage for the batch resolves in the
    same allowlist spirit as the single endpoint — the bare draft/verify/
    online enum, no publish ids, versions, or binding detail — and, like
    the single endpoint, never exposes owner, runtime, template, or
    credential metadata to callers who intentionally do not need owner
    permission.
    """
    items = await asyncio.to_thread(
        bot_service.list_bot_classifications,
        [
            {"bot_id": item.bot_id, "entity_id": item.entity_id}
            for item in body.bots
        ],
    )
    return envelope(BotClassificationList(items=[
        BotClassificationQueryResult.model_validate(item) for item in items
    ]), request)
