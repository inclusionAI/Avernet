"""Gate the OpenAPI routes that expose market CLI."""

from typing import Annotated

from fastapi import Depends, HTTPException

from agentclaw.community.adapters.http.openapi_v1.contracts import ErrorEnvelope, error_example
from agentclaw.community.adapters.http.openapi_v1.dependencies import Principal, require_principal
from agentclaw.community.adapters.http.openapi_v1.principal import (
    ActingCallerDep,
    caller_owner_id,
    require_granted_addressed_bot,
)
from agentclaw.community.di import Injected
from agentclaw.community.di.managed_cli_config import ManagedCliConfig

ManagedCliConfigDep = Annotated[ManagedCliConfig, Injected(ManagedCliConfig)]

MANAGED_CLI_FORBIDDEN = {
    403: {
        "model": ErrorEnvelope,
        "description": "Market CLI is disabled for this user or access is forbidden.",
        **error_example(403, "Forbidden"),
    },
}


def _require_visible(config: ManagedCliConfig, user_id: str) -> None:
    if not config.is_managed_cli_visible(user_id):
        raise HTTPException(status_code=403, detail="Market CLI is disabled for this user")


async def require_market_cli_visible(
    principal: Annotated[Principal, Depends(require_principal)],
    config: ManagedCliConfigDep,
) -> None:
    _require_visible(config, caller_owner_id(principal))


async def require_bot_cli_visible(
    caller: ActingCallerDep,
    config: ManagedCliConfigDep,
    _granted_owner: Annotated[str, Depends(require_granted_addressed_bot)],
) -> None:
    _require_visible(config, caller.user_id)
