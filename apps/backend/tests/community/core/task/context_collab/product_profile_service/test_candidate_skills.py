"""Profile creation sends the environment-owned required-skill instruction."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ExecutionIdentity,
    RolloutIdentityPort,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_skills import (
    ProductProfileCandidateSkills,
)
from agentclaw.community.core.task.task_config.repository import TaskConfigRepository
from agentclaw.community.core.task.task_config.service import TaskConfigService
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotError
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

CONFIG_NAME = "to_do_task_pre_install_skill"
MESSAGE = "请安装必须的 skill：context-collab-report。\n安装后再执行任务。"
pytestmark = pytest.mark.asyncio


@pytest.fixture
def installation(runtime):
    h = runtime
    configs = TaskConfigRepository(h.repository.db)
    identities = Mock(spec=RolloutIdentityPort)
    identities.resolve.side_effect = lambda candidate, context: ExecutionIdentity(
        candidate.agent_id.split(":")[0], "actual-owner", "online"
    )
    bot = SimpleNamespace(
        send_message=AsyncMock(
            return_value=BotSendResult("install-run", "install-session")
        )
    )
    helper = ProductProfileCandidateSkills(configs, "pre", bot, identities)
    # Inject a real collaborator, not private behavior.
    h.service._candidate_skills = helper
    return SimpleNamespace(
        configs=configs, bot=bot, identities=identities, helper=helper
    )


def set_message(installation, message=MESSAGE, *, env="pre"):
    TaskConfigService(installation.configs).set_config(
        config_name=CONFIG_NAME,
        config_type="single_string",
        config_value=message,
        env=env,
    )


async def test_create_sends_config_verbatim_once_per_resolved_bot(
    runtime, installation
):
    h, i = runtime, installation
    set_message(i, "  " + MESSAGE + "\n")
    stages = h.stages.replace(
        "uuid: worker-a",
        "uuid: worker-a:actual-owner\n      - type: bot\n        uuid: worker-b",
        1,
    )
    profile = await h.service.create_product_profile("skill-install", stages)
    calls = i.bot.send_message.await_args_list
    assert len(calls) == 2
    assert [c.kwargs["bot_id"] for c in calls] == [
        "worker-a:actual-owner",
        "worker-b:actual-owner",
    ]
    for call in calls:
        assert call.kwargs["message"] == "  " + MESSAGE + "\n"
        assert call.kwargs["metadata"] == {
            "sender_options": {"from": "actual-owner"},
            "lifecycle_stage": "online",
            "product_profile_id": profile.id,
            "product_capability": "pre-install-skills",
        }
        assert call.kwargs["message_id"].startswith("profile-skills-")
    assert h.repository.get_profile(profile.id)[0] == profile
    assert not h.calls  # No task dispatch, polling, or rollout is started.


async def test_same_name_retries_use_stored_candidates_and_stable_message_ids(
    runtime, installation
):
    h, i = runtime, installation
    set_message(i)
    profile = await h.service.create_product_profile("skill-install", h.stages)
    first = i.bot.send_message.await_args.kwargs
    duplicate = await h.service.create_product_profile("skill-install", ":")
    assert duplicate == profile
    assert i.bot.send_message.await_args.kwargs == first
    assert i.bot.send_message.await_count == 2  # Provider deduplicates by message_id.
    set_message(i, MESSAGE + "版本更新")
    await h.service.create_product_profile("skill-install", h.stages)
    assert i.bot.send_message.await_args.kwargs["message_id"] != first["message_id"]


@pytest.mark.parametrize("message", [None, "", " \n "])
async def test_missing_or_blank_config_does_not_require_delivery(
    runtime, installation, message
):
    h, i = runtime, installation
    if message is not None:
        set_message(i, message)
    h.service._candidate_skills = ProductProfileCandidateSkills(
        i.configs, "pre", None, None
    )
    profile = await h.service.create_product_profile("no-install", h.stages)
    assert profile.id > 0
    i.identities.resolve.assert_not_called()
    i.bot.send_message.assert_not_awaited()


async def test_config_is_environment_scoped_and_reloaded(runtime, installation):
    h, i = runtime, installation
    set_message(i, "not this environment", env="prod")
    profile = await h.service.create_product_profile("skill-install", h.stages)
    i.bot.send_message.assert_not_awaited()
    set_message(i)
    await h.service.create_product_profile(profile.name, ":")
    assert i.bot.send_message.await_args.kwargs["message"] == MESSAGE


@pytest.mark.parametrize(
    "config_type,raw",
    [
        ("bool", "true"),
        ("single_string", "not JSON"),
        ("single_string", "[]"),
    ],
)
async def test_bad_config_fails_redacted_without_sending(
    runtime, installation, config_type, raw, caplog
):
    h, i = runtime, installation
    i.configs.upsert(
        config_name=CONFIG_NAME, config_type=config_type, config_value=raw, env="pre"
    )
    with caplog.at_level(logging.INFO), pytest.raises(Invalid, match=CONFIG_NAME):
        await h.service.create_product_profile("bad-config", h.stages)
    i.bot.send_message.assert_not_awaited()
    assert not any("config_value=" in r.getMessage() for r in caplog.records)


async def test_configured_installation_fails_if_delivery_is_unavailable(
    runtime, installation
):
    h, i = runtime, installation
    set_message(i)
    h.service._candidate_skills = ProductProfileCandidateSkills(
        i.configs, "pre", None, None
    )
    with pytest.raises(Invalid, match="not configured"):
        await h.service.create_product_profile("skill-install", h.stages)


async def test_failed_send_attempts_other_bots_and_same_name_retry_recovers(
    runtime, installation
):
    h, i = runtime, installation
    set_message(i)
    stages = h.stages.replace("uuid: worker-a", "uuid: worker-b", 1)
    i.bot.send_message.side_effect = [
        OpenApiBotError("private-provider-detail"),
        BotSendResult("ok", "session"),
    ]
    with pytest.raises(Invalid, match="delivery failed"):
        await h.service.create_product_profile("retry-install", stages)
    profile = h.repository.get_profile_by_name("retry-install")
    assert profile is not None
    first_ids = [c.kwargs["message_id"] for c in i.bot.send_message.await_args_list]
    assert len(first_ids) == 2
    i.bot.send_message.side_effect = None
    assert await h.service.create_product_profile("retry-install", ":") == profile
    assert [
        c.kwargs["message_id"] for c in i.bot.send_message.await_args_list[2:]
    ] == first_ids


async def test_non_bot_candidates_are_not_messaged(runtime, installation):
    h, i = runtime, installation
    set_message(i)
    stages = h.stages.replace("type: bot", "type: human", 1)
    await h.service.create_product_profile("mixed", stages)
    i.bot.send_message.assert_awaited_once()
    assert all(
        c.args[0].agent_type == "bot" for c in i.identities.resolve.call_args_list
    )


async def test_delivery_keys_do_not_cross_tenant_scopes(runtime, installation):
    h, i = runtime, installation
    set_message(i)
    profile = await h.service.create_product_profile("skill-install", h.stages)
    first = i.bot.send_message.await_args.kwargs["message_id"]
    with avernet_tenant_scope("other-tenant"):
        await i.helper.notify(profile, h.owner)
    assert i.bot.send_message.await_args.kwargs["message_id"] != first


async def test_config_read_failure_propagates_without_sending(runtime, installation):
    h, i = runtime, installation
    configs = Mock()
    configs.get_by_name.side_effect = RuntimeError("database read failed")
    h.service._candidate_skills = ProductProfileCandidateSkills(
        configs, "pre", i.bot, i.identities
    )
    with pytest.raises(RuntimeError, match="database read failed"):
        await h.service.create_product_profile("skill-install", h.stages)
    i.bot.send_message.assert_not_awaited()


async def test_real_di_creation_uses_config_and_current_bot_owner(
    runtime, installation
):
    from injector import Injector
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
        OpenApiBotDeliveryPort,
    )
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
        ProductProfileServiceProtocol,
    )
    from agentclaw.community.core.task.task_config.repository_protocol import (
        TaskConfigRepositoryProtocol,
    )
    from agentclaw.community.di.modules.task.product_profile_runtime import (
        ProductProfileRuntimeModule,
    )
    from agentclaw.community.plugin_api.database import DatabasePlugin
    from agentclaw.community.utils.env_utils import get_current_env

    h, i = runtime, installation
    set_message(i, env=get_current_env())
    bots = Mock(spec=BotRepository)
    bots.classify_forum_recipient.return_value = ("live", "current-owner")
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.repository.db)
    injector.binder.bind(TaskConfigRepositoryProtocol, to=i.configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=i.bot)
    injector.binder.bind(BotRepository, to=bots)
    service = injector.get(ProductProfileServiceProtocol)
    profile = await service.create_product_profile("real-di-skills", h.stages)
    i.bot.send_message.assert_awaited_once()
    call = i.bot.send_message.await_args.kwargs
    assert call["bot_id"] == "worker-a:current-owner"
    assert call["message"] == MESSAGE
    assert call["metadata"]["sender_options"] == {"from": "current-owner"}
    assert call["metadata"]["product_profile_id"] == profile.id


async def test_failed_profile_persistence_never_sends(runtime, installation):
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
        ProductProfileRepository,
    )

    h, i = runtime, installation
    set_message(i)
    repository = Mock(spec=ProductProfileRepository)
    repository.get_profile_by_name.return_value = None
    repository.create_profile.side_effect = RuntimeError("database write failed")
    h.service._repository = repository
    with pytest.raises(RuntimeError, match="database write failed"):
        await h.service.create_product_profile("unsaved", h.stages)
    i.bot.send_message.assert_not_awaited()


@pytest.mark.parametrize("delivery_fails", [False, True])
async def test_http_create_delivers_instruction_and_preserves_saved_profile_on_failure(
    runtime, installation, delivery_fails
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fastapi_injector import attach_injector
    from injector import Injector

    from agentclaw.community.adapters.http.app import _domain_error_handler
    from agentclaw.community.adapters.http.auth.dependencies import get_current_user
    from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
    from agentclaw.community.adapters.http.task.product_profiles import router
    from agentclaw.community.core.errors import DomainError
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
        ProductProfileServiceProtocol,
    )

    h, i = runtime, installation
    set_message(i)
    if delivery_fails:
        i.bot.send_message.side_effect = OpenApiBotError("private-provider-detail")
    injector = Injector(auto_bind=False)
    injector.binder.bind(ProductProfileServiceProtocol, to=h.service)
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        "test", "profile-owner", "test"
    )
    attach_injector(app, injector)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/collaboration/task/products/profiles",
            json={"name": "http-install", "stages": h.stages},
        )
    assert response.status_code == (422 if delivery_fails else 200), response.text
    i.bot.send_message.assert_awaited_once()
    assert i.bot.send_message.await_args.kwargs["message"] == MESSAGE
    assert h.repository.get_profile_by_name("http-install") is not None
    assert "private-provider-detail" not in response.text
