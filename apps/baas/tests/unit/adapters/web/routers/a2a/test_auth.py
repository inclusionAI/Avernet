from __future__ import annotations

import pytest
from fastapi import HTTPException

from secbaas.community.adapters.web.routers.a2a import A2aGatewayRouteRegistrar
from secbaas.community.api.a2a import A2aGatewayConfig


class _FakeValidator:
    def __init__(self, valid: bool) -> None:
        self.valid = valid
        self.tokens: list[str] = []

    async def verify(self, token: str):
        self.tokens.append(token)
        return object() if self.valid else None


def _registrar(valid: bool = True) -> tuple[A2aGatewayRouteRegistrar, _FakeValidator]:
    validator = _FakeValidator(valid)
    registrar = A2aGatewayRouteRegistrar(
        config=A2aGatewayConfig(),
        plugin=object(),
        run_dispatcher=object(),
        task_engine=object(),
        api_key_validator=validator,
    )
    return registrar, validator


@pytest.mark.asyncio
async def test_bearer_token_is_required() -> None:
    registrar, validator = _registrar()

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization=None)

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail["code"] == 40101
    assert validator.tokens == []


@pytest.mark.asyncio
async def test_malformed_bearer_token_is_rejected() -> None:
    registrar, validator = _registrar()

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization="Token abc")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == 40002
    assert validator.tokens == []


@pytest.mark.asyncio
async def test_invalid_bearer_token_is_rejected() -> None:
    registrar, validator = _registrar(valid=False)

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization="Bearer bad-token")

    assert exc_info.value.status_code == 401
    assert validator.tokens == ["bad-token"]


@pytest.mark.asyncio
async def test_valid_bearer_token_is_accepted() -> None:
    registrar, validator = _registrar()

    await registrar._validate_bearer_token(authorization="Bearer good-token")

    assert validator.tokens == ["good-token"]
