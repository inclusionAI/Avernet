"""Stage-aware market CLI startup through the device bootstrap service."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.acli_clis.bundle_state import (
    MARKET_CLI_PLATFORM,
    CliBundleState,
)
from agentclaw.community.core.devices.services.cli_bootstrap import MarketCliBootstrap
from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord
from agentclaw.community.core.skill_center.services.skill_set_clis import (
    BotCliCollector,
)

BOT = {
    "id": 7,
    "bot_id": "bot",
    "bot_type": "service",
    "owner_id": "owner",
    "entity_id": "owner",
    "binding_id": 1,
    "active_engine": "openclaw",
}


def release(publish_id, status, binding, code):
    return SimpleNamespace(
        id=publish_id,
        status=status,
        source_bot_pk=7,
        env="dev",
        gmt_create=datetime.now(),
        ext={
            "binding": binding,
            "managed_cli": {
                "platform_key": MARKET_CLI_PLATFORM,
                "frozen_cli_codes": [code],
                "bundle_cli_codes": [code],
                "bundle_sha256": "f" * 64,
                "oss_key": f"bundle-{code}",
                "compression": "gzip",
            },
        },
    )


@pytest.mark.parametrize(
    ("device_id", "stage", "publish_id", "code"),
    [
        ("DEVICE-draft", "DRAFT", None, "draft-cli"),
        ("DEVICE-verify", "VERIFY", "12", "verify-cli"),
        ("DEVICE-online", "ONLINE", "10", "v1-cli"),
        ("DEVICE-caller", "ONLINE", "11", "v2-cli"),
    ],
)
def test_stage_selects_frozen_release_and_its_bundle(
    device_id, stage, publish_id, code
):
    publishes, bindings, instances, signer, grants, desired, bundles = (
        Mock() for _ in range(7)
    )
    desired.list_installed_clis.return_value = {"draft-cli"}
    old = release(10, "success", {"online": 2}, "v1-cli")
    superseded = release(11, "upgraded", {"online": 2}, "v2-cli")
    verify = release(12, "validate_pub", {"verify": 3}, "verify-cli")
    publishes.list_by_source_bots.return_value = [verify, superseded, old]
    publishes.get_by_id.side_effect = {10: old, 11: superseded, 12: verify}.get
    bindings.get_by_ids.return_value = [
        SimpleNamespace(id=1, device_id="draft", device_provider="baas"),
        SimpleNamespace(id=2, device_id="online", device_provider="baas"),
        SimpleNamespace(id=3, device_id="verify", device_provider="baas"),
    ]
    instances.list_runtime_instances.return_value = [
        {"ext": {"bot_uuid": "caller", "service_bot_publish_id": 11}},
    ]
    signer.sign_get_url.side_effect = lambda key: f"https://example.test/{key}"
    bundles.get.return_value = CliBundleRecord(
        "default",
        "dev",
        7,
        "draft",
        MARKET_CLI_PLATFORM,
        "e" * 64,
        "bundle-previous",
        "gzip",
        10,
        ("previous-cli",),
    )
    bootstrap = MarketCliBootstrap(
        state=CliBundleState(desired, bundles),
        publishes=publishes,
        bindings=bindings,
        instances=instances,
        signer=signer,
        grants=grants,
        list_devices=lambda uuid: [{"device_uuid": f"DEVICE-{uuid}"}],
        get_device=lambda _: {},
    )

    result = bootstrap.resolve(bot=BOT, device_id=device_id, binding=None)

    assert result["stage"] == stage
    assert result["publish_id"] == publish_id
    assert result["strict"] == (stage != "DRAFT")
    assert result["desired_clis"] == [{"code": code, "acli_pkg": code}]
    if stage == "DRAFT":
        assert result["bundle"]["cli_codes"] == ["previous-cli"]
        grants.ensure_cli_grants.assert_not_called()
    else:
        assert result["bundle"]["url"] == f"https://example.test/bundle-{code}"
        assert grants.ensure_cli_grants.call_args.kwargs["items"][0]["cli_code"] == code
        desired.list_installed_clis.assert_not_called()
        desired.excluded_default_cli_codes.return_value = set()
        collector = BotCliCollector(desired, lambda: publishes)
        assert code in collector.collect_bot_active_clis(BOT, publish_id=publish_id)
        assert "draft-cli" not in collector.collect_bot_active_clis(
            BOT, publish_id=publish_id
        )


@pytest.mark.parametrize("extra_config", [
    {"metadata": {"market_cli_release": {"locator": "7:12:verify", "bot_id": "bot"}}},
    {"deploy_config": {
        "tc_bot_id": "bot",
        "envs": {"AGENTCLAW_MARKET_CLI_RELEASE": "7:12:verify"},
    }},
])
def test_new_replica_resolves_exact_release_before_binding_commit(extra_config):
    publishes, bindings, instances, signer, grants, desired, bundles = (
        Mock() for _ in range(7)
    )
    desired.list_installed_clis.return_value = {"draft-cli"}
    built = release(12, "built", {}, "verify-cli")
    publishes.list_by_source_bots.return_value = [built]
    bootstrap = MarketCliBootstrap(
        state=CliBundleState(desired, bundles),
        publishes=publishes,
        bindings=bindings,
        instances=instances,
        signer=signer,
        grants=grants,
        list_devices=Mock(),
        get_device=lambda _: {"extra_config": extra_config},
    )

    metadata = bootstrap.resolve(bot=BOT, device_id="DEVICE-new", binding=None)

    assert metadata["publish_id"] == "12"
    assert metadata["stage"] == "VERIFY"
    assert metadata["desired_clis"] == [
        {"code": "verify-cli", "acli_pkg": "verify-cli"}
    ]
    bindings.get_by_ids.assert_not_called()


@pytest.mark.parametrize("bot_type", ["personal", "service"])
def test_empty_market_runtime_skips_provider_signing_and_grants(bot_type):
    publishes, bindings, instances, signer, grants, desired, bundles = (
        Mock() for _ in range(7)
    )
    desired.list_installed_clis.return_value = set()
    publishes.list_by_source_bots.return_value = []
    get_device, list_devices = Mock(), Mock()
    bootstrap = MarketCliBootstrap(
        state=CliBundleState(desired, bundles),
        publishes=publishes,
        bindings=bindings,
        instances=instances,
        signer=signer,
        grants=grants,
        list_devices=list_devices,
        get_device=get_device,
    )

    assert (
        bootstrap.resolve(
            bot={**BOT, "bot_type": bot_type}, device_id="DEVICE-zero", binding=None
        )
        is None
    )

    bundles.get.assert_not_called()
    signer.sign_get_url.assert_not_called()
    grants.ensure_cli_grants.assert_not_called()
    get_device.assert_not_called()
    list_devices.assert_not_called()


@pytest.mark.parametrize("runtime", [None, {"stage": "VERIFY", "strict": True}])
def test_router_keeps_default_bootstrap_fields_when_projecting_market_runtime(runtime):
    from agentclaw.community.core.devices.services.device_service_router import (
        DeviceServiceRouter,
    )

    repository, bot_query, provider, passport, scope, market = (
        Mock() for _ in range(6)
    )
    bot_query.get_by_id_and_owner.return_value = {
        **BOT,
        "ext": {"passport": {"agent_code": "agent-code"}},
    }
    passport.query_token.return_value = "token"
    scope.reconcile.return_value = SimpleNamespace(
        manifest_version="v1",
        manifest_digest="f" * 64,
        cli_codes=("default-cli", "retained-grant"),
        default_cli_codes=("default-cli",),
    )
    market.resolve.return_value = runtime
    service = DeviceServiceRouter(
        repository=repository,
        bot_query=bot_query,
        providers={"baas": provider},
        default_provider_key="baas",
        passport_plugin=passport,
        cli_scope_reconciler=scope,
        market_cli_bootstrap=market,
    )

    assert service.bootstrap_device_auth(
        device_id="DEVICE-test", bot_id="bot", owner_id="owner"
    ) == {
        "agent_code": "agent-code",
        "cli_manifest_version": "v1",
        "cli_manifest_digest": "f" * 64,
        "cli_codes": ["default-cli"],
        "market_cli_runtime": runtime,
    }
    market.resolve.assert_called_once_with(
        bot=bot_query.get_by_id_and_owner.return_value,
        device_id="DEVICE-test",
        binding=repository.get_by_device_id.return_value,
    )
