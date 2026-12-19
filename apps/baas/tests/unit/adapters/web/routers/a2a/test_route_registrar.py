from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from secbaas.community.adapters.web.routers.a2a import A2aGatewayRouteRegistrar
from secbaas.community.api.a2a import A2aGatewayConfig

_TOKEN_SECRET = "other_manual_secbaas_bcn_to_provider_token"


class _FakeSecretPlugin:
    def __init__(self, secrets: dict[str, str]) -> None:
        self.secrets = secrets
        self.requested: list[str] = []

    def get_secret(self, secret_name: str) -> str:
        self.requested.append(secret_name)
        if secret_name not in self.secrets:
            raise RuntimeError(f"Secret not found: {secret_name}")
        return self.secrets[secret_name]


class _FakeA2aPlugin:
    def build_router(
        self,
        *,
        run_dispatcher: object,
        task_engine: object,
        public_base_url: str,
    ) -> APIRouter:
        router = APIRouter(prefix="/a2a")

        @router.get("/rpc")
        async def rpc() -> dict[str, bool]:
            return {"ok": True}

        @router.get("/.well-known/agent-card.json")
        async def agent_card() -> dict[str, str]:
            return {"protocol": "a2a"}

        return router


@pytest.fixture(autouse=True)
def _without_env_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BCS_BAAS_DOWNLINK_TOKEN", raising=False)


@pytest.mark.asyncio
async def test_a2a_routes_validate_bearer_token_regardless_of_path() -> None:
    secret_plugin = _FakeSecretPlugin({_TOKEN_SECRET: "good-token"})
    registrar = A2aGatewayRouteRegistrar(
        config=A2aGatewayConfig(public_base_url="http://localhost:8888"),
        plugin=_FakeA2aPlugin(),
        run_dispatcher=object(),
        task_engine=object(),
        secret_plugin=secret_plugin,
    )
    app = FastAPI()
    await registrar.register_route(app)

    client = TestClient(app)
    assert client.get("/a2a/rpc").status_code == 401
    assert client.get("/a2a/.well-known/agent-card.json").status_code == 401

    assert (
        client.get(
            "/a2a/rpc",
            headers={"Authorization": "Token malformed"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/a2a/rpc",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )

    rpc = client.get("/a2a/rpc", headers={"Authorization": "Bearer good-token"})
    card = client.get(
        "/a2a/.well-known/agent-card.json",
        headers={"Authorization": "Bearer good-token"},
    )

    assert rpc.status_code == 200
    assert rpc.json() == {"ok": True}
    assert card.status_code == 200
    assert card.json() == {"protocol": "a2a"}
    assert secret_plugin.requested == [_TOKEN_SECRET] * 3
