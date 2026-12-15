from __future__ import annotations

from dependency_injector.wiring import Provide, inject
from fastapi import Depends, Header, HTTPException, Request, status

from secbaas.community.api.api_gateway import APIKeyValidator
from secbaas.community.bootstrap import ApplicationContainer

_A2A_RPC_PATH = "/a2a/rpc"


@inject
async def validate_rpc_bearer_token(
    request: Request,
    authorization: str | None = Header(None),
    validator: APIKeyValidator = Depends(
        Provide[ApplicationContainer.services.api_key_validator]
    ),
) -> None:
    """Validate the Bearer token only on the A2A JSON-RPC endpoint.

    Other A2A routes, notably the public Agent Card endpoint, are allowed to be
    anonymous. This guard is attached to the mounted A2A router as a router-level
    dependency.
    """

    if request.url.path != _A2A_RPC_PATH:
        return

    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": 40101, "message": "Token missing"},
        )

    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": 40002, "message": "Parameter missing"},
        )

    record = await validator.verify(parts[1])
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": 40103, "message": "Token invalid"},
        )
