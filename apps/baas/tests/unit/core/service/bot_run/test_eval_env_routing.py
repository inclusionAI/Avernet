from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.bot_runtime import BotServiceError
from secbaas.community.api.device_manage import PaasError
from secbaas.community.api.eval_env import EvalEnvContext
from secbaas.community.core.service.bot_run._binding_resolver import BotBindingResolver
from secbaas.community.core.service.bot_run._bot_run_utils import (
    build_chat_metadata,
    is_caller_mode,
)
from secbaas.community.core.service.bot_run._eval_env_headers import (
    binding_target,
    queued_eval_binding_replaced,
)
from secbaas.community.plugins.eval_env.real._real_session_log import RealEvalSessionLog
from secbaas.community.spi.bot_service import BotBindingData


@pytest.mark.asyncio
async def test_named_eval_resolves_exact_binding_and_relay_metadata():
    plugin = MagicMock(get_binding=AsyncMock(return_value=MagicMock()))
    meta = dict(
        eval_env_id="environment",
        default_tag="eval",
        bot_options={"lifecycle_stage": "eval"},
    )
    await BotBindingResolver(plugin).resolve_binding(bot_id="bot:owner", metadata=meta)
    assert plugin.get_binding.await_args.kwargs["eval_env_id"] == "environment"
    assert (
        build_chat_metadata(meta, "run", RealEvalSessionLog())["eval_env_id"]
        == "environment"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["eval", "default"])
async def test_eval_id_cannot_override_status_only_caller(tag):
    binding = BotBindingData(
        "bot", "owner", "service", "openclaw", device_provider="baas"
    )
    resolver = BotBindingResolver(
        MagicMock(get_binding=AsyncMock(return_value=binding))
    )
    metadata = {"user_id": "caller", **EvalEnvContext(tag).to_metadata()}
    info = await resolver.resolve_binding(bot_id="bot:owner", metadata=metadata)
    assert is_caller_mode(metadata, info)

    metadata["eval_env_id"] = "environment"
    with pytest.raises(BotServiceError):
        await resolver.resolve_binding(bot_id="bot:owner", metadata=metadata)


@pytest.mark.asyncio
async def test_eval_teclaw_user_id_is_not_a_caller_selector():
    binding = BotBindingData(
        "bot", "owner", "service", "teclaw", device_provider="teclaw"
    )
    resolver = BotBindingResolver(
        MagicMock(get_binding=AsyncMock(return_value=binding))
    )
    metadata = {"user_id": "user", **EvalEnvContext(env_id="environment").to_metadata()}
    info = await resolver.resolve_binding(bot_id="bot:owner", metadata=metadata)
    assert not is_caller_mode(metadata, info)
    assert binding_target(metadata, info) == [
        "environment",
        info.binding_id,
        info.device_id,
    ]


@pytest.mark.asyncio
async def test_eval_id_and_explicit_caller_credentials_rejected_before_lookup():
    plugin = MagicMock(get_binding=AsyncMock())
    metadata = {
        "user_id": "caller",
        "caller_token": "test-only",
        **EvalEnvContext(env_id="environment").to_metadata(),
    }
    with pytest.raises(PaasError):
        await BotBindingResolver(plugin).resolve_binding(
            bot_id="bot:owner", metadata=metadata
        )
    plugin.get_binding.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tag,scene",
    [("eval-p-foo", "rsi_eval"), ("eval", "rsi_eval"), ("eval-v2", "legacy")],
)
async def test_private_and_legacy_runs_do_not_acquire_standard_eval_scope(tag, scene):
    metadata = {
        "bot_options": {"lifecycle_stage": "eval"},
        "default_tag": tag,
        "biz_scene": scene,
    }
    plugin = MagicMock(
        get_binding=AsyncMock(
            return_value=BotBindingData("bot", "owner", "service", "openclaw")
        )
    )
    info = await BotBindingResolver(plugin).resolve_binding(
        bot_id="bot:owner", metadata=metadata
    )
    assert binding_target(metadata, info) is None
    assert EvalEnvContext.from_run_metadata(metadata) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tag,stage", [("eval-p-foo", "eval"), ("eval", "online")])
async def test_named_target_never_degrades_to_non_eval(tag, stage):
    plugin = MagicMock(get_binding=AsyncMock())
    with pytest.raises(PaasError):
        await BotBindingResolver(plugin).resolve_binding(
            bot_id="bot:owner",
            lifecycle_stage=stage,
            metadata={"eval_env_id": "test", "default_tag": tag},
        )
    plugin.get_binding.assert_not_called()


def test_eval_env_metadata_relays_the_lifecycle_header():
    from secbaas.community.core.service.bot_run._eval_env_headers import eval_headers

    metadata = {"eval_id": "eval-root", **EvalEnvContext("eval", "one").to_metadata()}
    assert eval_headers(metadata) == {
        "X-Eval-Id": "eval-root",
        "X-Agentclaw-Default-Tag": "eval",
        "X-Eval-Env-Id": "one",
    }


@pytest.mark.parametrize("env_id", [None, "env-a"])
def test_message_retry_cannot_change_zone_even_when_session_ids_can_repeat(env_id):
    from secbaas.community.core.service.bot_run._eval_env_headers import (
        check_existing_run,
    )

    original = EvalEnvContext("eval", env_id).to_metadata()
    check_existing_run(original, original)
    with pytest.raises(BotServiceError):
        check_existing_run(original, EvalEnvContext("default", env_id).to_metadata())
    with pytest.raises(BotServiceError):
        check_existing_run(original, EvalEnvContext("eval", "env-b").to_metadata())


@pytest.mark.parametrize("tag", [None, "default", "eval-p-old", "eval-test"])
def test_teclaw_non_eval_create_preserves_source_identity(tag):
    from secbaas.community.api.device_manage import DeviceConfig
    from secbaas.community.core.service.device_manage._eval_env_target import (
        _teclaw_create_target,
    )

    ext = {"bot_id": "source", "stage": "eval"}
    if tag is not None:
        ext["default_tag"] = tag
    config = DeviceConfig.model_validate(
        {"deploy_config": {"teclaw_bot_config": {"engine_ext": ext}}}
    )
    bot_config, logical_id = _teclaw_create_target(
        config.deploy_config.teclaw_bot_config, "BOT-env"
    )
    assert logical_id is None
    assert bot_config == {"engine_ext": ext}


@pytest.mark.parametrize("bot_uuid", [None, "", " "])
def test_teclaw_eval_requires_server_assigned_uuid(bot_uuid):
    from secbaas.community.api.device_manage import DeviceConfig
    from secbaas.community.core.service.device_manage._eval_env_target import (
        _teclaw_create_target,
    )

    config = DeviceConfig.model_validate(
        {
            "metadata": {"bot_uuid": bot_uuid},
            "deploy_config": {
                "teclaw_bot_config": {
                    "engine_ext": {"default_tag": "eval", "bot_id": "source"}
                }
            },
        }
    )
    with pytest.raises(ValueError, match="bot_uuid"):
        _teclaw_create_target(
            config.deploy_config.teclaw_bot_config, config.metadata["bot_uuid"]
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [["new", 10, "BOT-one"], ["old", 20, "BOT-one"], ["old", 10, "BOT-two"]],
)
async def test_queue_rejects_changed_lifecycle_or_replacement_resource(replacement):
    original = ["old", 10, "BOT-one"]
    info = MagicMock(binding_id=replacement[1], device_id=replacement[2])
    # Stored metadata keeps the queue selector when the worker re-resolves.
    same = MagicMock(binding_id=original[1], device_id=original[2])
    stale = EvalEnvContext(default_tag="eval", env_id=original[0]).to_metadata()
    assert not queued_eval_binding_replaced(stale, same, {"eval_target": original})
    # A legacy main request may omit the ID when the binding still agrees.
    plain = dict(stale)
    del plain["eval_env_id"]
    assert not queued_eval_binding_replaced(plain, same, {"eval_target": original})
    changed = EvalEnvContext(default_tag="eval", env_id=replacement[0]).to_metadata()
    assert queued_eval_binding_replaced(changed, info, {"eval_target": original})
    # Without a snapshot the run follows the ordinary re-resolution path.
    assert not queued_eval_binding_replaced(changed, info, {})


def test_teclaw_uses_server_assigned_environment_uuid():
    from secbaas.community.api.device_manage import (
        DeviceCallbackContext,
        DeviceConfig,
        TeClawDeviceConfig,
    )
    from secbaas.community.core.service.device_manage._eval_env_target import (
        _teclaw_create_target,
    )

    config = DeviceConfig.model_validate(
        {
            "metadata": {"bot_uuid": "BOT-env"},
            "deploy_config": {
                "teclaw_bot_config": {
                    "key": "value",
                    "bot_id": "source",
                    "engine_ext": {
                        "default_tag": "eval",
                        "stage": "eval",
                        "bot_id": "source",
                        "owner_id": "owner",
                    },
                },
            },
        }
    )
    bot_config, logical_id = _teclaw_create_target(
        config.deploy_config.teclaw_bot_config, config.metadata["bot_uuid"]
    )
    create = TeClawDeviceConfig(
        logical_id=logical_id,
        teclaw_bot_config=bot_config,
        callback_context=DeviceCallbackContext(
            callback_url="https://example.test",
            publish_id="3",
            device_uuid="DEVICE-one",
            tenant="test",
            operator="owner",
        ),
    ).to_create_config()
    assert create.logical_id == "BOT-env" and create.teclaw_bot_config == {
        "key": "value",
        "engine_ext": {"default_tag": "eval", "stage": "eval", "owner_id": "owner"},
    }
    assert config.deploy_config.teclaw_bot_config["engine_ext"]["bot_id"] == "source"
    assert config.deploy_config.teclaw_bot_config["bot_id"] == "source"
    assert "env_name" not in config.deploy_config.model_dump()
    assert create.callback_context.device_uuid == "DEVICE-one"


@pytest.mark.asyncio
async def test_real_binding_plugin_sends_id_on_eval_lookup():
    from secbaas.community.plugins.bot_service import AiohttpBotServicePlugin

    plugin = AiohttpBotServicePlugin(base_url="https://example.test")
    response = MagicMock(status=200)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    response.json = AsyncMock(
        return_value={"success": False, "error_code": 404, "message": "not found"}
    )
    plugin._session = MagicMock(closed=False)
    plugin._session.get.return_value = response
    with pytest.raises(PaasError):
        await plugin.get_binding(
            "bot", "owner", "eval", default_tag="eval", eval_env_id="id"
        )
    assert plugin._session.get.call_count == 1
    assert plugin._session.get.call_args.kwargs["params"] == {
        "stage": "eval",
        "owner_id": "owner",
        "default_tag": "eval",
        "eval_env_id": "id",
    }
