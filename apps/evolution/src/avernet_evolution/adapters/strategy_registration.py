"""Platform-wide developer API, independent of Bot grants and Worker credentials."""

import json
import secrets

from fastapi import APIRouter, Request
from jsonschema.exceptions import SchemaError
from pydantic import SecretStr

from ..core.evolution_strategy.snapshot import LIMIT
from ..plugin_api import StrategyPublisher
from .control import response


def registration_router(publisher: StrategyPublisher | None, token: SecretStr | None) -> APIRouter:
    router = APIRouter(tags=["evolution"])

    @router.post("/openapi/v1/evolution/strategies")
    async def register(request: Request):
        if publisher is None or token is None:
            return response(request, status=404)
        scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            supplied.encode(), token.get_secret_value().encode()
        ):
            return response(request, status=401, headers={"WWW-Authenticate": "Bearer"})
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            return response(request, status=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > LIMIT:
                return response(request, status=413)
            body.extend(chunk)
        try:
            bundle = json.loads(body.decode("utf-8"))
            if not isinstance(bundle, dict):
                raise TypeError("expected an object")
            ref = await publisher.publish(bundle)
        except (
            TypeError,
            ValueError,
            SyntaxError,
            KeyError,
            SchemaError,
            RecursionError,
        ):
            # Provider errors can contain submitted source or private configuration.
            return response(request, status=422, error={"code": "invalid_strategy_bundle"})
        return response(request, {"strategy_ref": ref})

    return router
