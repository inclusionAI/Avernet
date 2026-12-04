"""Models group — ``/openapi/v1/bots/{bot_id}/models``.

An **operator console**: served to the addressed bot's owner and its
member-level collaborators, for the stage the request names (``?stage=``,
draft by default), and device-wide — see ``engine_runtime/gating.py`` and
``core/engine_runtime/gate.py``.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Path, Request

from agentclaw.community.adapters.http.openapi_v1.contracts import (
    BotIdPath,
    Envelope,
    Page,
    PageParamsDep,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.models.schemas import (
    Model,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.enums import (
    RuntimeStage,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import (
    DeviceUuidQuery,
    OwnerIdDep,
    StageQuery,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.friend_chat import (
    FriendUserIdQuery,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.sessions.backend import (
    resolve_session_backend,
)
from agentclaw.community.adapters.http.openapi_v1.principal import UserIdDep
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
    page as page_envelope,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.gating import (
    resolve_operable_bot,
)
from agentclaw.community.api.engine_runtime_service import EngineRuntimeRelayProtocol
from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
from agentclaw.community.api.human_bot_friendship_service import (
    HumanBotFriendshipServiceProtocol,
)
from agentclaw.community.core.engine_runtime.errors import EngineResourceNotFoundError
from agentclaw.community.core.engine_runtime.models import BotFacts
from agentclaw.community.di import Injected
from agentclaw.community.utils.runtime_list_timing import mark
from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute

router = APIRouter(
    prefix="/openapi/v1/bots/{bot_id}/models",
    tags=["models"],
    route_class=PublicAPIRoute,
)

#: The path parameter naming the model an operation addresses.
ModelIdPath = Annotated[
    str,
    Path(
        description="The model's id, exactly as returned by the model "
        "listing for this bot."
    ),
]


def _map_model(data: dict[str, Any]) -> Model:
    return Model(
        model_id=str(data.get("id", "")),
        name=str(data.get("name") or ""),
        provider=str(data.get("provider") or ""),
        runtime=data.get("runtime") if isinstance(data.get("runtime"), str) else None,
        **{key: value for key in ("display_name", "upstream_provider_id", "upstream_provider_name", "model_provider")
           if isinstance(value := data.get(key), str)},
        engine=[item for item in data["engine"] if isinstance(item, str)] if isinstance(data.get("engine"), list) else None,
    )


async def _resolve_model_facts(
    *, relay: EngineRuntimeRelayProtocol, friendships: HumanBotFriendshipServiceProtocol,
    expert: ExpertChatServiceProtocol, request: Request, bot_id: str, user_id: str,
    owner_id: str, stage: RuntimeStage, device_uuid: str | None,
    friend_user_id: str | None,
) -> tuple[BotFacts, RuntimeStage, str | None]:
    """Authorize a conversation subject while keeping model reads on Bot runtime."""
    if friend_user_id is None:
        return await resolve_operable_bot(
            relay, bot_id, caller_id=user_id, owner_id=owner_id,
            stage=stage.value, surface="models",
        ), stage, device_uuid
    facts = await resolve_session_backend(
        relay=relay, friendships=friendships, expert=expert, request=request,
        bot_id=bot_id, user_id=user_id, owner_id=owner_id,
        friend_user_id=friend_user_id, stage=stage, device_uuid=device_uuid,
    )
    if facts is not None:
        return facts, stage, device_uuid
    resolved_stage = RuntimeStage(await asyncio.to_thread(
        expert.resolve_chat_stage, bot_id, owner_id, stage.value,
    ))
    # Models are Bot configuration, not session-owned state.  After the subject
    # boundary is authorized, read them from the canonical service runtime.
    facts = await resolve_operable_bot(
        relay, bot_id, caller_id=owner_id, owner_id=owner_id,
        stage=resolved_stage.value, surface="models",
    )
    # A subject-scoped Caller/friend session is fixed by its ExpertChat
    # binding.  A stale shared-runtime instance selector must not override it.
    return facts, resolved_stage, None


@router.get("", response_model=Envelope[Page[Model]])
@envelope_errors
async def list_models(
    bot_id: BotIdPath,
    page: PageParamsDep,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    request: Request,
    stage: StageQuery = RuntimeStage.DRAFT,
    device_uuid: DeviceUuidQuery = None,
    f_user_id: FriendUserIdQuery = None,
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    expert: ExpertChatServiceProtocol = Injected(ExpertChatServiceProtocol),
    friendships: HumanBotFriendshipServiceProtocol = Injected(
        HumanBotFriendshipServiceProtocol
    ),
) -> Envelope[Page[Model]]:
    """List the models this bot's engine can route to."""
    mark("handler")
    facts, stage, device_uuid = await _resolve_model_facts(
        relay=relay, friendships=friendships, expert=expert, request=request,
        bot_id=bot_id, user_id=user_id, owner_id=owner_id, stage=stage,
        device_uuid=device_uuid, friend_user_id=f_user_id,
    )
    result = await relay.call(
        bot_id=bot_id,
        owner_id=owner_id,
        facts=facts,
        stage=stage.value,
        **({"device_uuid": device_uuid} if device_uuid is not None else {}),
        method="GET",
        path="/api/models",
    )
    # The engine wraps this one: data is {"models": [...], "total": n}, not a
    # bare list. Reading it as a list yields an empty page on every call against
    # a real device.
    payload = result.data if isinstance(result.data, dict) else {}
    raw = payload.get("models")
    raw = raw if isinstance(raw, list) else []
    mapped = [_map_model(d) for d in raw if isinstance(d, dict)]
    # Prefer the engine's own count; fall back to what we mapped.
    reported = payload.get("total")
    total = reported if isinstance(reported, int) else len(mapped)
    start = (page.page - 1) * page.page_size
    return page_envelope(total, mapped[start : start + page.page_size], request)


@router.get("/{model_id:path}", response_model=Envelope[Model])
@envelope_errors
async def get_model(
    bot_id: BotIdPath,
    model_id: ModelIdPath,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    request: Request,
    stage: StageQuery = RuntimeStage.DRAFT,
    device_uuid: DeviceUuidQuery = None,
    f_user_id: FriendUserIdQuery = None,
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    expert: ExpertChatServiceProtocol = Injected(ExpertChatServiceProtocol),
    friendships: HumanBotFriendshipServiceProtocol = Injected(
        HumanBotFriendshipServiceProtocol
    ),
) -> Envelope[Model]:
    """Get one model by id.

    Provider-qualified ids contain a slash (`openai/gpt-5.3`); pass the value
    exactly as the list endpoint returned it.
    """
    # The id is caller-controlled and spans slashes, and it is concatenated into
    # the engine path. httpx normalises dot segments when building the request,
    # so ".." would let a caller reach engine routes this surface deliberately
    # does not wrap — on their own bot, but still outside the published scope.
    # A model id never contains a dot segment.
    if any(part in ("..", ".") for part in model_id.split("/")):
        raise EngineResourceNotFoundError("invalid model id")
    facts, stage, device_uuid = await _resolve_model_facts(
        relay=relay, friendships=friendships, expert=expert, request=request,
        bot_id=bot_id, user_id=user_id, owner_id=owner_id, stage=stage,
        device_uuid=device_uuid, friend_user_id=f_user_id,
    )
    result = await relay.call(
        bot_id=bot_id,
        owner_id=owner_id,
        facts=facts,
        stage=stage.value,
        **({"device_uuid": device_uuid} if device_uuid is not None else {}),
        method="GET",
        path=f"/api/models/{model_id}",
    )
    if not isinstance(result.data, dict):
        raise EngineResourceNotFoundError(f"no model {model_id}")
    return envelope(_map_model(result.data), request)
