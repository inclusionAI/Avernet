"""Bot-addressed legacy BCN channel bindings; plugin routes stay unchanged."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from agentclaw.community.api.bcn_channel_service import BcnChannelServiceProtocol
from agentclaw.community.api.engine_runtime_service import EngineRuntimeRelayProtocol
from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    BotIdPath,
    Deleted,
    Envelope,
    EXAMPLE_TRACE_ID,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import (
    OwnerIdDep,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    UserIdDep,
    refuse_app_only_caller,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    created,
    deleted,
    envelope,
    envelope_errors,
)
from agentclaw.community.di import Injected
from .router import _authorize
from .bcn_schemas import (
    BcnBindingConflictData,
    BcnBindingCreate,
    BcnBindingResponse,
    BcnBindingsResponse,
)

router = APIRouter(
    prefix="/openapi/v1/bots/{bot_id}/channels/bcn-bindings",
    tags=["channels"],
    route_class=PublicAPIRoute,
)
_USER_AUTH = [Depends(refuse_app_only_caller)]


@router.get("", response_model=Envelope[BcnBindingsResponse], dependencies=_USER_AUTH)
@envelope_errors
async def list_bcn_bindings(
    bot_id: BotIdPath,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    service: BcnChannelServiceProtocol = Injected(BcnChannelServiceProtocol),
) -> Envelope[BcnBindingsResponse]:
    facts = await _authorize(
        relay=relay, bot_id=bot_id, user_id=user_id, owner_id=owner_id
    )
    result = await asyncio.to_thread(
        service.list_bindings, bot_id, facts.owner_id, dict(request.headers)
    )
    return envelope(BcnBindingsResponse.model_validate(result), request)


@router.post(
    "",
    status_code=201,
    response_model=Envelope[BcnBindingResponse],
    responses={
        409: {
            "model": Envelope[BcnBindingConflictData],
            "description": "Binding conflict. Includes the existing Bot or Group ID "
            "and name when visible to the caller, otherwise data is null.",
            "content": {
                "application/json": {
                    "example": {
                        "code": 409000,
                        "message": "Channel binding conflict",
                        "data": {
                            "error_code": "channel_binding_conflict",
                            "conflicting_target": {
                                "type": "bot",
                                "id": "assistant:entity",
                                "name": "Project assistant",
                            },
                        },
                        "request_id": EXAMPLE_TRACE_ID,
                    }
                }
            },
        },
    },
    dependencies=_USER_AUTH,
)
@envelope_errors
async def create_bcn_binding(
    bot_id: BotIdPath,
    body: BcnBindingCreate,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    service: BcnChannelServiceProtocol = Injected(BcnChannelServiceProtocol),
) -> Envelope[BcnBindingResponse]:
    facts = await _authorize(
        relay=relay, bot_id=bot_id, user_id=user_id, owner_id=owner_id
    )
    result = await asyncio.to_thread(
        service.create_binding,
        bot_id,
        facts.owner_id,
        body.binding_config(),
        dict(request.headers),
    )
    return created(BcnBindingResponse.model_validate(result), request)


@router.delete(
    "/{binding_id}", response_model=Envelope[Deleted], dependencies=_USER_AUTH
)
@envelope_errors
async def delete_bcn_binding(
    bot_id: BotIdPath,
    binding_id: Annotated[
        str,
        Path(
            min_length=1,
            description="Opaque binding ID returned by this Bot's BCN collection.",
        ),
    ],
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    service: BcnChannelServiceProtocol = Injected(BcnChannelServiceProtocol),
) -> Envelope[Deleted]:
    facts = await _authorize(
        relay=relay, bot_id=bot_id, user_id=user_id, owner_id=owner_id
    )
    await asyncio.to_thread(
        service.delete_binding,
        bot_id,
        facts.owner_id,
        binding_id,
        dict(request.headers),
    )
    return deleted(request)
