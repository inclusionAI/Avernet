from __future__ import annotations

import pytest

from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotNotAvailableError,
    HttpConnectionInfo,
)
from secbaas.community.core.service.a2a import BotHttpA2aTargetResolver
from secbaas.community.core.service.bot_run._baas_service import BaasBotServiceConfig


class _BindingResolver:
    def __init__(self, binding: BotBindingInfo | None) -> None:
        self._binding = binding
        self.calls: list[dict] = []

    async def resolve_binding(
        self,
        *,
        bot_id: str,
        metadata: dict,
        lifecycle_stage: str | None = None,
    ):
        self.calls.append(
            {
                "bot_id": bot_id,
                "metadata": metadata,
                "lifecycle_stage": lifecycle_stage,
            }
        )
        return self._binding


class _HttpResolver:
    def __init__(self, conn_info: HttpConnectionInfo) -> None:
        self.conn_info = conn_info
        self.calls: list[dict] = []
        self.paas_device_calls: list[dict] = []

    async def dispatch_bot_http_conn_info(
        self,
        *,
        bot_uuid: str,
        port: int,
        path: str,
        tenant: str,
        device_affinity: str | None = None,
        device_uuid: str | None = None,
    ):
        self.calls.append(
            {
                "bot_uuid": bot_uuid,
                "port": port,
                "path": path,
                "tenant": tenant,
                "device_affinity": device_affinity,
            }
        )
        return self.conn_info

    async def dispatch_paas_device_http_conn_info(
        self,
        *,
        paas_device_id: str,
        port: int,
        path: str,
    ):
        self.paas_device_calls.append(
            {
                "paas_device_id": paas_device_id,
                "port": port,
                "path": path,
            }
        )
        return self.conn_info


def _binding(
    *,
    device_props: dict | None = None,
    device_provider: str = "baas",
    device_id: str = "device-123",
) -> BotBindingInfo:
    return BotBindingInfo(
        bot_id="bot-123",
        entity_id="",
        device_id=device_id,
        device_provider=device_provider,
        binding_id=1,
        device_props=device_props or {},
        engine_type="openclaw",
    )


@pytest.mark.asyncio
async def test_target_resolver_uses_http_connection() -> None:
    http_resolver = _HttpResolver(
        HttpConnectionInfo(
            http_url="http://example.com/",
            token="token",
            device_id="device-123",
        )
    )
    binding_resolver = _BindingResolver(_binding())
    resolver = BotHttpA2aTargetResolver(
        binding_resolver=binding_resolver,
        http_resolver=http_resolver,
        config=BaasBotServiceConfig(),
    )

    target = await resolver.resolve(
        "bot-123",
        session_id="agent:main:ctx-123",
        metadata={"tenant": "tenant-123"},
    )

    assert target.bot_id == "bot-123"
    assert target.base_url == "http://example.com/"
    assert target.metadata["engine_type"] == "openclaw"
    assert target.metadata["token"] == "token"
    assert binding_resolver.calls == [
        {
            "bot_id": "bot-123",
            "metadata": {"tenant": "tenant-123"},
            "lifecycle_stage": "all",
        }
    ]
    assert http_resolver.calls == [
        {
            "bot_uuid": "device-123",
            "port": 20003,
            "path": "/",
            "tenant": "tenant-123",
            "device_affinity": "ctx-123",
        }
    ]
    assert http_resolver.paas_device_calls == []


@pytest.mark.asyncio
async def test_target_resolver_uses_arca_binding_device_id_directly() -> None:
    http_resolver = _HttpResolver(
        HttpConnectionInfo(
            http_url=(
                "http://proxy.example.com/proxypass/ARCA_ARCA-SANDBOX-test-001@0:20003/"
            ),
            token="token",
            device_id="ARCA-SANDBOX-test-001@0",
        )
    )
    resolver = BotHttpA2aTargetResolver(
        binding_resolver=_BindingResolver(
            _binding(
                device_provider="arca",
                device_id="ARCA-SANDBOX-test-001@0",
            )
        ),
        http_resolver=http_resolver,
        config=BaasBotServiceConfig(),
    )

    target = await resolver.resolve(
        "bot-123",
        metadata={"tenant": "tenant-123"},
    )

    assert target.base_url == (
        "http://proxy.example.com/proxypass/ARCA_ARCA-SANDBOX-test-001@0:20003/"
    )
    assert target.metadata["device_id"] == "ARCA-SANDBOX-test-001@0"
    assert http_resolver.calls == []
    assert http_resolver.paas_device_calls == [
        {
            "paas_device_id": "ARCA-SANDBOX-test-001@0",
            "port": 20003,
            "path": "/",
        }
    ]


@pytest.mark.asyncio
async def test_target_resolver_rejects_arca_binding_without_device_id() -> None:
    http_resolver = _HttpResolver(
        HttpConnectionInfo(http_url="http://example.com/", token="token")
    )
    resolver = BotHttpA2aTargetResolver(
        binding_resolver=_BindingResolver(
            _binding(device_provider="arca", device_id="")
        ),
        http_resolver=http_resolver,
        config=BaasBotServiceConfig(),
    )

    with pytest.raises(BotNotAvailableError):
        await resolver.resolve("bot-123")

    assert http_resolver.calls == []
    assert http_resolver.paas_device_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tags", "expected_stage"),
    [
        (["online", "other"], "online"),
        (["other", "verify"], "verify"),
        (["draft"], "draft"),
        (["other"], "all"),
        (None, "all"),
    ],
)
async def test_target_resolver_maps_tags_to_lifecycle_stage(
    tags: list[str] | None,
    expected_stage: str,
) -> None:
    binding_resolver = _BindingResolver(_binding())
    resolver = BotHttpA2aTargetResolver(
        binding_resolver=binding_resolver,
        http_resolver=_HttpResolver(
            HttpConnectionInfo(
                http_url="http://example.com/",
                token="token",
                device_id="device-123",
            )
        ),
        config=BaasBotServiceConfig(),
    )

    metadata = {"tenant": "tenant-123"}
    if tags is not None:
        metadata["tags"] = tags

    await resolver.resolve("bot-123", metadata=metadata)

    assert binding_resolver.calls[0]["lifecycle_stage"] == expected_stage


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metadata", "expected_tenant"),
    [
        ({"tenant": "tenant-123"}, "tenant-123"),
        ({"tenant": ""}, "team_claw"),
        ({"tenant": None}, "team_claw"),
        ({}, "team_claw"),
    ],
)
async def test_target_resolver_reads_tenant_from_metadata_only(
    metadata: dict,
    expected_tenant: str,
) -> None:
    http_resolver = _HttpResolver(
        HttpConnectionInfo(
            http_url="http://example.com/",
            token="token",
            device_id="device-123",
        )
    )
    resolver = BotHttpA2aTargetResolver(
        binding_resolver=_BindingResolver(
            _binding(device_props={"tenant": "device-tenant"})
        ),
        http_resolver=http_resolver,
        config=BaasBotServiceConfig(),
    )

    await resolver.resolve("bot-123", metadata=metadata)

    assert http_resolver.calls[0]["tenant"] == expected_tenant


@pytest.mark.asyncio
async def test_target_resolver_requires_a_binding() -> None:
    resolver = BotHttpA2aTargetResolver(
        binding_resolver=_BindingResolver(None),
        http_resolver=_HttpResolver(HttpConnectionInfo("http://example.com", "")),
        config=BaasBotServiceConfig(),
    )

    with pytest.raises(BotNotAvailableError):
        await resolver.resolve("bot-123")
