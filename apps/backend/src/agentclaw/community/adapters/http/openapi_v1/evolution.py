"""Bot-authorized Backend RSI control routes. No forwarding to plugin services."""

import re
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Annotated, Any

from agentclaw.community.api.evolution_binding_service import (
    BindingPreconditionFailed,
    EvolutionBindingServiceProtocol,
)
from agentclaw.community.api.evolution_catalog_service import (
    EvolutionCatalogServiceProtocol,
    ReleaseNotFound,
)
from agentclaw.community.api.evolution_run_service import RunConflict, RunReviewBody
from agentclaw.community.core.bot_management.addressing import ResolvedBotContext
from agentclaw.community.core.evolution_bindings import clawevolve
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionReleaseRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.spaces import SpaceRepositoryProtocol
from agentclaw.community.di import Injected
from agentclaw.community.di.evolution_control_config import (
    EvolutionControlConfig,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from avernet_evolution.control_contract import (
    BindingsBody,
    CancelBody,
    EvaluatorCatalog,
    RunBody,
    StrategyCatalog,
)
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from injector import ProviderOf
from starlette.concurrency import run_in_threadpool

from .authorization import PublicAPIRoute
from .authorization_rules_evolution import BASE
from .bot_access import resolve_legacy_bot
from .bots.config_manifest_support import audit_actor
from .bots.genome import bot_ref
from .contracts import Envelope
from .dependencies import Principal, require_principal
from .engine_runtime.params import OwnerIdDep
from .error_decorator import envelope_errors
from .evolution_offline import RunProvider, admitted_scope, dispatch
from .principal import ActingCallerDep, UserIdDep, call_user
from .response_envelopes import envelope

router = APIRouter(prefix=BASE, tags=["evolution"], route_class=PublicAPIRoute)
BotDep = Annotated[ResolvedBotContext, Depends(resolve_legacy_bot)]
ConfigDep = Annotated[EvolutionControlConfig, Injected(EvolutionControlConfig)]
CatalogService = Annotated[
    ProviderOf[EvolutionCatalogServiceProtocol],
    Injected(ProviderOf[EvolutionCatalogServiceProtocol]),
]
DraftService = Annotated[
    ProviderOf[EvolutionBindingServiceProtocol],
    Injected(ProviderOf[EvolutionBindingServiceProtocol]),
]


def require_backend(
    request: Request,
    config: ConfigDep,
    bot: BotDep,
    user_id: UserIdDep,
    releases: Annotated[
        ProviderOf[EvolutionReleaseRepositoryProtocol],
        Injected(ProviderOf[EvolutionReleaseRepositoryProtocol]),
    ],
    spaces: Annotated[
        ProviderOf[SpaceRepositoryProtocol],
        Injected(ProviderOf[SpaceRepositoryProtocol]),
    ],
) -> EvolutionControlConfig:
    if config.catalog_source != "backend":
        raise HTTPException(503, "Backend RSI is not enabled")
    if not config.clawevolve_catalog_repo or (
        request.method,
        request.url.path.rsplit("/", 1)[-1],
    ) not in {("GET", "strategies"), ("PUT", "bindings"), ("POST", "runs")}:
        return config
    if config.native_allowed(
        get_current_env(), get_current_avernet_tenant(), bot, user_id
    ):
        space = bot.bot.get("space_id")
        if not space:
            personal = spaces.get().get_personal_space(
                user_id=user_id, env=config.smoke_env
            )
            space = personal.id if personal else None
        if not space:
            from dataclasses import replace

            return replace(config, clawevolve_enabled=False)
        return config.resolve_native(releases.get(), space=str(space))
    return config


EnabledConfig = Annotated[EvolutionControlConfig, Depends(require_backend)]


async def delivery(
    request: Request,
    bot: BotDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    config: EnabledConfig,
    runs: RunProvider,
) -> Callable[[], Awaitable[Response]]:
    return partial(dispatch, request, bot, user_id, caller, config, runs)


Reply = Annotated[Callable[[], Awaitable[Response]], Depends(delivery)]
RunId = Annotated[
    str, Path(description="Evolution run ID scoped to the addressed Bot.")
]


# Document the wire preconditions without changing their established 428/400
# error semantics to FastAPI's missing-header 422.
_ETAG_RESPONSE = {
    200: {
        "headers": {
            "ETag": {
                "schema": {"type": "string"},
                "description": "Quoted binding revision.",
            }
        }
    }
}


def _required_header(name: str, description: str) -> dict:
    return {
        "parameters": [
            {
                "name": name,
                "in": "header",
                "required": True,
                "schema": {"type": "string"},
                "description": description,
            }
        ]
    }


@router.get(
    "/bindings", response_model=Envelope[dict[str, Any]], responses=_ETAG_RESPONSE
)
async def bindings(
    request: Request,
    response: Response,
    owner_id: OwnerIdDep,
    bot: BotDep,
    user_id: UserIdDep,
    config: EnabledConfig,
    drafts: DraftService,
):
    data = await run_in_threadpool(
        drafts.get().read_binding_draft,
        get_current_avernet_tenant(),
        bot.entity_id,
        bot.bot_id,
    )
    response.headers["ETag"] = f'"{data["etag"]}"'
    return envelope(data, request)


@router.put(
    "/bindings",
    response_model=Envelope[dict[str, Any]],
    responses=_ETAG_RESPONSE,
    openapi_extra=_required_header(
        "If-Match", "Use the quoted ETag returned by GET bindings."
    ),
)
async def put_bindings(
    request: Request,
    response: Response,
    owner_id: OwnerIdDep,
    payload: BindingsBody,
    bot: BotDep,
    caller: ActingCallerDep,
    user_id: UserIdDep,
    config: EnabledConfig,
    drafts: DraftService,
):
    if len(await request.body()) > 512 * 1024:
        raise HTTPException(413, "Evolution control request too large")
    tags = request.headers.getlist("if-match")
    if not tags:
        raise HTTPException(428, "If-Match is required")
    if len(tags) != 1 or not re.fullmatch(r'"(?:[0-9a-f]{32})?"', tags[0]):
        raise HTTPException(412, "Expected the quoted binding revision")
    try:
        data = await run_in_threadpool(
            drafts.get().replace_binding_draft,
            get_current_avernet_tenant(),
            bot.entity_id,
            bot.bot_id,
            audit_actor(caller, user_id),
            tags[0][1:-1],
            payload.bindings,
            native_image=config.clawevolve_image
            if not caller.is_application
            and config.native_allowed(
                get_current_env(), get_current_avernet_tenant(), bot, user_id
            )
            else "",
        )
    except BindingPreconditionFailed:
        raise HTTPException(412, "Binding revision has changed") from None
    except (ValueError, ReleaseNotFound):
        raise HTTPException(
            422, "Invalid binding draft or unknown plugin version"
        ) from None
    response.headers["ETag"] = f'"{data["etag"]}"'
    return envelope(data, request)


@router.post(
    "/runs",
    status_code=202,
    response_model=Envelope[dict[str, Any]],
    openapi_extra=_required_header(
        "Idempotency-Key", "Reuse the same key when retrying this submission."
    ),
)
async def submit(owner_id: OwnerIdDep, payload: RunBody, reply: Reply):
    return await reply()


@router.get("/runs", response_model=Envelope[dict[str, Any]])
async def runs(
    owner_id: OwnerIdDep,
    reply: Reply,
    page: int = Query(1, ge=1, description="One-based page number."),
    page_size: int = Query(
        20, ge=1, le=100, description="Maximum runs returned per page."
    ),
):
    return await reply()


@router.get("/runs/{run_id}", response_model=Envelope[dict[str, Any]])
async def run(owner_id: OwnerIdDep, run_id: RunId, reply: Reply):
    return await reply()


@router.post("/runs/{run_id}:cancel", response_model=Envelope[dict[str, Any]])
async def cancel(
    owner_id: OwnerIdDep, run_id: RunId, payload: CancelBody, reply: Reply
):
    return await reply()


@router.post("/runs/{run_id}/review", response_model=Envelope[dict[str, Any]])
@envelope_errors
async def review(
    request: Request,
    owner_id: OwnerIdDep,
    run_id: RunId,
    payload: RunReviewBody,
    bot: BotDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    config: EnabledConfig,
    principal: Annotated[Principal, Depends(require_principal)],
    runs: RunProvider,
):
    _, _, scope = await admitted_scope(request, bot, user_id, caller, config)
    if call_user(user_id=user_id, principal=principal) != bot.current_owner_id:
        raise HTTPException(403, "Current human Bot owner required")
    service = runs.get()
    row = await run_in_threadpool(
        service.journal_port().get, scope, run_id
    )  # allow-run-in-threadpool
    if row is None:
        raise HTTPException(404, "Run not found")
    target = bot_ref(dict(bot.bot), owner_id=bot.current_owner_id, bot_id=bot.bot_id)
    try:
        result = await service.review(
            row, target, user_id, payload, config.approved_profiles()
        )
    except RunConflict:
        raise HTTPException(
            409, "Candidate not eligible or a different decision was already recorded"
        ) from None
    return envelope(result, request)


@router.get("/runs/{run_id}/candidates", response_model=Envelope[dict[str, Any]])
async def candidates(owner_id: OwnerIdDep, run_id: RunId, reply: Reply):
    return await reply()


@router.get("/runs/{run_id}/strategy-output", response_model=Envelope[dict[str, Any]])
async def strategy_output(owner_id: OwnerIdDep, run_id: RunId, reply: Reply):
    response = await reply()
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/runs/{run_id}/evidence", response_model=Envelope[dict[str, Any]])
async def evidence(
    owner_id: OwnerIdDep,
    run_id: RunId,
    reply: Reply,
    after: int = Query(
        0, ge=0, description="Return evidence events after this cursor."
    ),
):
    return await reply()


@router.get(
    "/strategies",
    response_model=Envelope[StrategyCatalog],
    summary="List strategy versions for this Bot",
)
async def strategies(
    request: Request,
    owner_id: OwnerIdDep,
    bot: BotDep,
    user_id: UserIdDep,
    config: EnabledConfig,
    catalog: CatalogService,
):
    data = await run_in_threadpool(
        catalog.get().list_strategy_releases, get_current_avernet_tenant()
    )
    if config.native_allowed(
        get_current_env(), get_current_avernet_tenant(), bot, user_id
    ):
        for i, item in enumerate(data.strategies):
            if f"{item.id}@{item.version}" == clawevolve.STRATEGY:
                data.strategies[i] = item.model_copy(
                    update={"enabled": True, "conformance": "native"}
                )
    return envelope(data, request)


@router.get(
    "/evaluators",
    response_model=Envelope[EvaluatorCatalog],
    summary="List evaluation method versions for this Bot",
)
async def evaluators(
    request: Request,
    owner_id: OwnerIdDep,
    bot: BotDep,
    user_id: UserIdDep,
    config: EnabledConfig,
    catalog: CatalogService,
):
    return envelope(
        await run_in_threadpool(
            catalog.get().list_evaluator_releases, get_current_avernet_tenant()
        ),
        request,
    )
