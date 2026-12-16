"""Private CI ingress. Deliberately absent from Bot OpenAPI and Gateway."""

import hashlib
import hmac
import json
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from agentclaw.community.api.evolution_catalog_service import (
    EvolutionCatalogServiceProtocol,
    ReleaseConflict,
    ReleaseKind,
    ReleaseOutsideScope,
)
from agentclaw.community.di import Injected
from agentclaw.community.di.evolution_control_config import (
    EvolutionControlConfig,
    PublisherScope,
)

router = APIRouter(
    prefix="/api/internal/evolution-publisher/v1", include_in_schema=False
)
_MAX_BYTES = 32 * 1024


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate release key")
        result[k] = v
    return result


ConfigDep = Annotated[EvolutionControlConfig, Injected(EvolutionControlConfig)]
CatalogDep = Annotated[
    EvolutionCatalogServiceProtocol, Injected(EvolutionCatalogServiceProtocol)
]


@router.post("/strategies", status_code=201)
async def publish_strategy(
    request: Request, config: ConfigDep, service: CatalogDep
) -> Response:
    return await _publish(
        request,
        config.strategy_publisher,
        service,
        "strategy",
        native_repo=(
            config.clawevolve_catalog_repo
            if config.publisher_tenant == config.builtin_data_tenant
            else ""
        ),
    )


@router.post("/evaluators", status_code=201)
async def publish_evaluator(
    request: Request, config: ConfigDep, service: CatalogDep
) -> Response:
    return await _publish(request, config.evaluator_publisher, service, "evaluator")


async def _publish(
    request: Request,
    scope: PublisherScope,
    service: EvolutionCatalogServiceProtocol,
    kind: ReleaseKind,
    *,
    native_repo: str = "",
) -> Response:
    if not scope.token_sha256:
        raise HTTPException(404)
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if (
        scheme.lower() != "bearer"
        or len(token) < 32
        or not hmac.compare_digest(
            hashlib.sha256(token.encode()).hexdigest(), scope.token_sha256
        )
    ):
        raise HTTPException(401, "Invalid publisher credential")
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise HTTPException(415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > _MAX_BYTES:
            raise HTTPException(413)
        data.extend(chunk)
    try:
        payload = json.loads(data, object_pairs_hook=_unique)
        if not isinstance(payload, dict):
            raise ValueError
        namespace = scope.namespace
        if native_repo and kind == "strategy":
            from agentclaw.community.core.evolution_bindings.clawevolve import STRATEGY

            record = payload.get("registration")
            if isinstance(record, dict) and (
                record.get("id"),
                record.get("version"),
            ) == tuple(STRATEGY.split("@")):
                runtime = record.get("runtime")
                if not isinstance(runtime, dict) or not str(
                    runtime.get("image")
                ).startswith(native_repo + "@sha256:"):
                    raise ReleaseOutsideScope
                namespace = STRATEGY.partition("/")[0]
        created = await run_in_threadpool(
            service.register,
            scope.tenant,
            namespace,
            scope.image_prefix,
            kind,
            payload,
        )
    except (RecursionError, ValueError):
        raise HTTPException(422, f"Invalid {kind} descriptor") from None
    except ReleaseOutsideScope:
        raise HTTPException(403, "Release outside publisher scope") from None
    except ReleaseConflict:
        raise HTTPException(
            409, "Version already registered with different content"
        ) from None
    return Response(status_code=201 if created else 200)
