"""Public product delivery assembly, independent of enterprise DTOs/modules."""

import logging
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from injector import Injector, Module, provider

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
    OpenApiBotDeliveryPort,
    OpenApiBotError,
)
from agentclaw.community.core.task.context_collab.l5_methods.openapi_rollout_execution import (
    OpenApiRolloutExecution,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutExecutionPort,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.capabilities import (
    UnavailableRolloutExecution,
)
from agentclaw.community.di.config import OpenApiBotConfig
from agentclaw.community.di.modules import config_module
from agentclaw.community.di.modules.openapi_bot_config_module import (
    OpenApiBotConfigModule,
)
from agentclaw.community.di.modules.task import product_bot_delivery as module
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.secret_resolver import SecretResolver


@pytest.fixture
def configured(monkeypatch):
    block = {
        "base_url": "https://baas.example",
        "api_key_secret": "nonprod-key-reference",
        "api_key_secret_prod": "prod-key-reference",
    }
    monkeypatch.setattr(
        config_module, "read_user_config", lambda: {"openapi_bot": block}
    )
    monkeypatch.setattr(module, "get_current_env", lambda: "pre")
    return block


def injector(*, named=True):
    return Injector(
        [
            OpenApiBotConfigModule(),
            module.ProductBotDeliveryModule(use_secret_names=named),
            ProductProfileRuntimeModule(),
        ],
        auto_bind=False,
    )


def test_public_config_reader_does_not_need_enterprise_dto(configured):
    inj = injector()
    cfg = inj.get(OpenApiBotConfig)
    assert cfg.base_url == configured["base_url"]
    assert configured["api_key_secret"] == cfg.api_key_secret
    assert inj.get(OpenApiBotConfig) is cfg


@pytest.mark.parametrize(
    "raw", [None, [], "private-config-value", {"api_key_secret": 12}]
)
def test_config_rejects_malformed_values_without_echoing_them(monkeypatch, raw):
    monkeypatch.setattr(config_module, "read_user_config", lambda: {"openapi_bot": raw})
    with pytest.raises(ValueError, match="openapi_bot") as caught:
        injector().get(OpenApiBotConfig)
    assert "private-config-value" not in str(caught.value)


def test_named_delivery_and_execution_assemble_offline_in_avernet(configured):
    inj = injector()
    resolver = Mock()
    resolver.get_secret.side_effect = AssertionError("construction must be offline")
    inj.binder.bind(SecretResolver, to=resolver)
    inj.binder.bind(BotRepository, to=object())
    execution = inj.get(RolloutExecutionPort)
    assert isinstance(execution, OpenApiRolloutExecution)
    assert isinstance(execution.bot, L1OpenApiBotDelivery)
    assert execution.bot is inj.get(OpenApiBotDeliveryPort)
    assert inj.get(RolloutExecutionPort) is execution
    assert execution.bot.base_url == "https://baas.example"
    resolver.get_secret.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env,secret_name",
    [("pre", "nonprod-key-reference"), ("prod", "prod-key-reference")],
)
async def test_named_secret_is_resolved_for_real_http_headers(
    configured, monkeypatch, env, secret_name
):
    monkeypatch.setattr(module, "get_current_env", lambda: env)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={"code": 0, "data": {"message_id": "run", "session_id": "session"}},
        )

    monkeypatch.setattr(
        module,
        "L1OpenApiBotDelivery",
        partial(L1OpenApiBotDelivery, transport=httpx.MockTransport(handler)),
    )
    resolver = Mock()
    resolver.get_secret.return_value = SimpleNamespace(
        secret_value="resolved-bearer-value"
    )
    inj = injector()
    inj.binder.bind(SecretResolver, to=resolver)
    delivery = inj.get(OpenApiBotDeliveryPort)
    result = await delivery.send_message(
        bot_id="worker:owner", message="build", metadata={}
    )
    assert result.session_id == "session"
    resolver.get_secret.assert_called_once_with(secret_name)
    assert requests[0].headers["authorization"] == "Bearer resolved-bearer-value"
    assert requests[0].url.host == "baas.example"
    assert requests[0].extensions["timeout"] == {
        "connect": 60.0,
        "read": 60.0,
        "write": 60.0,
        "pool": 60.0,
    }
    assert secret_name not in requests[0].headers["authorization"]


@pytest.mark.parametrize(
    "env,host,key",
    [
        ("pre", "https://pre.example", "dummy"),
        ("dev", "https://baas.example", "dummy"),
        ("prod", "https://baas.example", "example"),
    ],
)
def test_community_literal_credentials_keep_environment_selection(
    configured, monkeypatch, env, host, key
):
    configured.update(
        base_url_pre="https://pre.example",
        api_key_secret="dummy",
        api_key_secret_prod="example",
    )
    monkeypatch.setattr(module, "get_current_env", lambda: env)
    delivery = injector(named=False).get(OpenApiBotDeliveryPort)
    assert delivery.base_url == host
    assert delivery._headers()["Authorization"] == f"Bearer {key}"


@pytest.mark.parametrize("field", ["base_url", "api_key_secret"])
def test_missing_configuration_remains_fail_closed(configured, field, caplog):
    caplog.set_level(logging.INFO, logger="start")
    configured[field] = ""
    inj = injector()
    inj.binder.bind(BotRepository, to=object())
    assert inj.get(OpenApiBotDeliveryPort) is None
    assert isinstance(inj.get(RolloutExecutionPort), UnavailableRolloutExecution)
    assert "runtime.delivery.unavailable" in caplog.text
    assert "runtime.execution.unavailable" in caplog.text
    assert "nonprod-key-reference" not in caplog.text


def test_explicit_provider_failure_is_not_swallowed(configured, caplog):
    class BrokenRepository(Module):
        @provider
        def bots(self) -> BotRepository:
            raise RuntimeError("private initialization payload")

    inj = injector(named=False)
    inj.binder.install(BrokenRepository())
    caplog.set_level(logging.INFO, logger="start")
    with pytest.raises(
        ContextCollabValidationError, match="BotRepository initialization failed"
    ):
        inj.get(RolloutExecutionPort)
    assert "dependency=BotRepository error_type=RuntimeError" in caplog.text
    assert "private initialization payload" not in caplog.text


def test_missing_secret_resolver_does_not_turn_name_into_literal(configured):
    with pytest.raises(
        ContextCollabValidationError,
        match="OpenApiBotDeliveryPort initialization failed",
    ):
        injector().get(RolloutExecutionPort)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, RuntimeError("private-backend-detail")])
async def test_secret_resolution_failure_is_redacted_and_can_recover(
    configured, monkeypatch, caplog, failure
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"status": "RUNNING"}})

    monkeypatch.setattr(
        module,
        "L1OpenApiBotDelivery",
        partial(L1OpenApiBotDelivery, transport=httpx.MockTransport(handler)),
    )
    resolver = Mock()
    resolver.get_secret.side_effect = [
        failure,
        SimpleNamespace(secret_value="recovered-key"),
    ]
    inj = injector()
    inj.binder.bind(SecretResolver, to=resolver)
    delivery = inj.get(OpenApiBotDeliveryPort)
    caplog.set_level(logging.INFO, logger="start")
    with pytest.raises(OpenApiBotError) as caught:
        await delivery.get_run("run")
    assert requests == []
    assert "private-backend-detail" not in str(caught.value) + caplog.text
    assert "nonprod-key-reference" not in str(caught.value) + caplog.text
    await delivery.get_run("run")
    assert len(requests) == 1
    assert requests[0].headers["authorization"] == "Bearer recovered-key"


@pytest.mark.parametrize("profile_name", ["CORP", "CORP_TEST", "LOCAL_K8S"])
def test_container_installs_named_delivery_without_enterprise_runtime_bindings(
    configured, monkeypatch, profile_name
):
    from agentclaw.community.di import container
    from agentclaw.community.di.modules.infrastructure.community.task_runner_integration import (
        TaskRunnerIntegrationModule,
    )
    from agentclaw.community.di.profile import DeployProfile
    from agentclaw.community.di.profile_modules import modules_for

    # Substitute only the infrastructure column to stay offline/corp-free.
    # Omit its config provider so the actual shared root must supply the DTO.
    offline_column = [
        m
        for m in modules_for(DeployProfile.TEST)
        if not isinstance(m, TaskRunnerIntegrationModule)
    ]
    monkeypatch.setattr(container, "modules_for", lambda profile: offline_column)
    resolver = Mock()
    resolver.get_secret.side_effect = AssertionError("assembly must be offline")

    class HostPorts(Module):
        def configure(self, binder):
            binder.bind(SecretResolver, to=resolver)
            binder.bind(BotRepository, to=object())

    inj = container.build_injector(
        profile=DeployProfile[profile_name], extra_modules=[HostPorts()]
    )
    assert inj.get(OpenApiBotConfig).base_url == "https://baas.example"
    execution = inj.get(RolloutExecutionPort)
    assert isinstance(execution, OpenApiRolloutExecution)
    assert isinstance(execution.bot, L1OpenApiBotDelivery)
    resolver.get_secret.assert_not_called()
    resolver.get_secret.side_effect = None
    resolver.get_secret.return_value = SimpleNamespace(secret_value="resolved-root-key")
    assert execution.bot._headers()["Authorization"] == "Bearer resolved-root-key"
    resolver.get_secret.assert_called_once_with("nonprod-key-reference")


def test_product_profile_runtime_alone_does_not_bind_collaboration_sync():
    from agentclaw.community.core.task.task_center.collab_sync import CollaborationSync

    inj = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    assert not inj.binder.has_explicit_binding_for(CollaborationSync)
