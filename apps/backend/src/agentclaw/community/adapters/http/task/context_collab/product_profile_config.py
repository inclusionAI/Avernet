"""Authenticated super-admin delivery of the cross-scope, config-only operation."""

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.adapters.http.auth.dependencies import require_super_admin
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from agentclaw.community.adapters.http.task.product_profiles import authenticated_actor
from agentclaw.community.api.task.product_profile_config_admin import (
    ProductProfileConfigAdminProtocol,
)
from agentclaw.community.di import Injected


class ProfileConfigReplace(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    config: str = Field(
        min_length=1,
        max_length=65535,
        description="Complete product-profile/config@2 or compatible config@1 YAML; at most 65,535 UTF-8 bytes.",
    )


router = APIRouter(
    prefix="/context_collab/product_profiles",
    tags=["product-profiles"],
    route_class=ProductBodyLimitRoute,
    dependencies=[Depends(require_super_admin), Depends(authenticated_actor)],
)


@router.put(
    "/{profile_id}/config",
    response_model=Envelope[dict],
    summary="Replace only Profile config by global ID (super-admin, cross-scope)",
)
@envelope_errors
async def replace_profile_config(
    private_body: ProfileConfigReplace,
    request: Request,
    profile_id: int = Path(gt=0, le=9223372036854775807),
    service: ProductProfileConfigAdminProtocol = Injected(
        ProductProfileConfigAdminProtocol
    ),
) -> Envelope[dict]:
    identity = await service.replace_config(profile_id, private_body.config)
    return envelope({"profile_id": identity}, request)
