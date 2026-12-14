"""Read the tenant-wide CLI catalog without resolving a bot."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, Field

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.bots.schemas_acli_clis import (
    AcliMarketDetail,
    AcliMarketItem,
    AcliMarketPageResult,
)
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    Envelope,
    ErrorEnvelope,
    USER_SCOPED_403,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import Principal, require_principal
from agentclaw.community.adapters.http.openapi_v1.principal import caller_owner_id
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.cli_market_service import CliMarketServiceProtocol
from agentclaw.community.di import Injected
from agentclaw.community.di.managed_cli_config import ManagedCliConfig
from agentclaw.community.utils.cli_catalog import CLI_CODE_MAX_LENGTH, CLI_CODE_PATTERN

router = APIRouter(
    prefix="/openapi/v1/bots/market",
    tags=["market"],
    route_class=PublicAPIRoute,
)


async def require_market_cli_caller(
    principal: Annotated[Principal, Depends(require_principal)],
) -> None:
    caller_owner_id(principal)


@router.get(
    "/clis",
    response_model=Envelope[AcliMarketPageResult],
    responses={
        **USER_SCOPED_403,
        502: {"model": ErrorEnvelope, "description": "CLI catalog unavailable."},
    },
    dependencies=[Depends(require_market_cli_caller)],
)
@envelope_errors
async def search_acli_market(
    request: Request,
    keyword: Annotated[
        str, Query(max_length=100, description="Search text; empty lists the whole market.")
    ] = "",
    page_no: Annotated[int, Query(ge=1, le=10_000, description="1-based page.")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Page size.")] = 20,
    service: CliMarketServiceProtocol = Injected(CliMarketServiceProtocol),
    category: Annotated[str | None, Query(max_length=100, description="Filter by catalog category.")] = None,
    sort_by: Annotated[str | None, Query(max_length=100, description="Sort order understood by the CLI catalog.")] = None,
) -> Envelope[AcliMarketPageResult]:
    """One page of published acli market tools matching the keyword."""
    page = await service.search_market(
        keyword=keyword, category=category, sort_by=sort_by,
        page_no=page_no, page_size=page_size,
    )
    return envelope(
        AcliMarketPageResult(
            items=[AcliMarketItem.model_validate(item, from_attributes=True) for item in page.items],
            total=page.total,
            has_more=page.has_more,
        ),
        request,
    )


class ManagedCliAvailability(BaseModel):
    """Deployment visibility of the Market CLI UI."""

    visible: bool = Field(description="Whether clients should display the Market CLI UI.")


@router.get(
    "/clis/availability",
    response_model=Envelope[ManagedCliAvailability],
    dependencies=[Depends(require_market_cli_caller)],
)
async def get_managed_cli_availability(
    request: Request,
    config: Annotated[ManagedCliConfig, Injected(ManagedCliConfig)],
) -> Envelope[ManagedCliAvailability]:
    """Report whether clients should display the Market CLI UI."""
    return envelope(ManagedCliAvailability(visible=config.enabled), request)


@router.get(
    "/clis/{cli_code}",
    response_model=Envelope[AcliMarketDetail],
    responses={
        **USER_SCOPED_403,
        404: {"model": ErrorEnvelope, "description": "Published CLI not found."},
        502: {"model": ErrorEnvelope, "description": "CLI catalog unavailable."},
    },
    dependencies=[Depends(require_market_cli_caller)],
)
@envelope_errors
async def get_acli_market_detail(
    request: Request,
    cli_code: Annotated[
        str, Path(
            min_length=1, max_length=CLI_CODE_MAX_LENGTH, pattern=CLI_CODE_PATTERN,
            description="Bare CLI package code in the catalog.",
        )
    ],
    service: CliMarketServiceProtocol = Injected(CliMarketServiceProtocol),
) -> Envelope[AcliMarketDetail]:
    """Published metadata for one CLI, addressed by its bare CLI code."""
    entry = await service.get_detail(cli_code)
    return envelope(AcliMarketDetail.model_validate(entry, from_attributes=True), request)


__all__ = ["router"]
