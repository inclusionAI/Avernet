from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from secbaas.community.adapters.web.routers.a2a.auth import validate_rpc_bearer_token


class _FakeValidator:
    def __init__(self, valid: bool) -> None:
        self.valid = valid
        self.tokens: list[str] = []

    async def verify(self, token: str):
        self.tokens.append(token)
        return object() if self.valid else None


def _request(path: str) -> SimpleNamespace:
    return SimpleNamespace(url=SimpleNamespace(path=path))


@pytest.mark.asyncio
async def test_non_rpc_a2a_route_is_public() -> None:
    validator = _FakeValidator(True)
    await validate_rpc_bearer_token(
        request=_request("/a2a/.well-known/agent-card.json"),
        authorization=None,
        validator=validator,
    )
    assert validator.tokens == []


@pytest.mark.asyncio
async def test_rpc_route_requires_bearer_token() -> None:
    validator = _FakeValidator(True)
    with pytest.raises(HTTPException) as exc_info:
        await validate_rpc_bearer_token(
            request=_request("/a2a/rpc"),
            authorization=None,
            validator=validator,
        )
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail["code"] == 40101


@pytest.mark.asyncio
async def test_rpc_route_rejects_malformed_bearer_token() -> None:
    validator = _FakeValidator(True)
    with pytest.raises(HTTPException) as exc_info:
        await validate_rpc_bearer_token(
            request=_request("/a2a/rpc"),
            authorization="Token abc",
            validator=validator,
        )
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == 40002


@pytest.mark.asyncio
async def test_rpc_route_rejects_invalid_bearer_token() -> None:
    validator = _FakeValidator(False)
    with pytest.raises(HTTPException) as exc_info:
        await validate_rpc_bearer_token(
            request=_request("/a2a/rpc"),
            authorization="Bearer bad-token",
            validator=validator,
        )
    assert exc_info.value.status_code == 401
    assert validator.tokens == ["bad-token"]


@pytest.mark.asyncio
async def test_rpc_route_accepts_valid_bearer_token() -> None:
    validator = _FakeValidator(True)
    await validate_rpc_bearer_token(
        request=_request("/a2a/rpc"),
        authorization="Bearer good-token",
        validator=validator,
    )
    assert validator.tokens == ["good-token"]
