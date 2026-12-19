from __future__ import annotations

import pytest
from fastapi import HTTPException

from secbaas.community.adapters.web.routers.a2a import A2aGatewayRouteRegistrar
from secbaas.community.api.a2a import A2aGatewayConfig

_TOKEN_SECRET = "other_manual_secbaas_bcn_to_provider_token"


class _FakeSecretPlugin:
    def __init__(self, secrets: dict[str, str] | None = None) -> None:
        self.secrets = secrets or {}
        self.requested: list[str] = []

    def get_secret(self, secret_name: str) -> str:
        self.requested.append(secret_name)
        if secret_name not in self.secrets:
            raise RuntimeError(f"Secret not found: {secret_name}")
        return self.secrets[secret_name]


def _registrar(
    expected_token: str | None = "expected-token",
) -> tuple[A2aGatewayRouteRegistrar, _FakeSecretPlugin]:
    secrets = {_TOKEN_SECRET: expected_token} if expected_token is not None else {}
    secret_plugin = _FakeSecretPlugin(secrets)
    registrar = A2aGatewayRouteRegistrar(
        config=A2aGatewayConfig(),
        plugin=object(),
        run_dispatcher=object(),
        task_engine=object(),
        secret_plugin=secret_plugin,
    )
    return registrar, secret_plugin


@pytest.fixture(autouse=True)
def _without_env_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BCS_BAAS_DOWNLINK_TOKEN", raising=False)


@pytest.mark.asyncio
async def test_bearer_token_is_required() -> None:
    registrar, secret_plugin = _registrar()

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization=None)

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail["code"] == 40101
    assert secret_plugin.requested == []


@pytest.mark.asyncio
async def test_malformed_bearer_token_is_rejected() -> None:
    registrar, secret_plugin = _registrar()

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization="Token abc")

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail["code"] == 40103
    assert secret_plugin.requested == []


@pytest.mark.asyncio
async def test_invalid_bearer_token_is_rejected() -> None:
    registrar, secret_plugin = _registrar()

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization="Bearer bad-token")

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail["code"] == 40103
    assert secret_plugin.requested == [_TOKEN_SECRET]


@pytest.mark.asyncio
async def test_valid_bearer_token_is_accepted() -> None:
    registrar, _ = _registrar()

    await registrar._validate_bearer_token(authorization="Bearer expected-token")


@pytest.mark.asyncio
async def test_env_token_overrides_secret_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registrar, secret_plugin = _registrar()
    monkeypatch.setenv("BCS_BAAS_DOWNLINK_TOKEN", "env-token")

    await registrar._validate_bearer_token(authorization="Bearer env-token")

    with pytest.raises(HTTPException) as exc_info:
        await registrar._validate_bearer_token(authorization="Bearer expected-token")

    assert exc_info.value.status_code == 401
    assert secret_plugin.requested == []


@pytest.mark.asyncio
async def test_missing_expected_token_accepts_any_bearer_token() -> None:
    registrar, secret_plugin = _registrar(expected_token=None)

    await registrar._validate_bearer_token(authorization="Bearer local-token")

    assert secret_plugin.requested == [_TOKEN_SECRET]
