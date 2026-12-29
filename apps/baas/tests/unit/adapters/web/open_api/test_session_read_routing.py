"""Session GET routing at the HTTP → runner → binding-provider boundary."""

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from secbaas.community.adapters.web.routers.open_api.dependencies import (
    validate_api_key,
)
from secbaas.community.adapters.web.routers.open_api.session_router import router
from secbaas.community.api.api_gateway import APIKeyRecord
from secbaas.community.api.bot_runtime import (
    MessageInfo,
    SessionInfo,
    SessionRuntimeStatus,
)
from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.core.service.bot_run import (
    BotBindingResolver,
    BotRunner,
    BotServiceSelector,
)
from secbaas.community.spi.bot_service import BotBindingData, BotServicePlugin

EVAL_ENV_TAG_HEADER = "X-Agentclaw-Default-Tag"
URL = "/openapi/v1/sessions"
ROUTES = ("", "/session", "/session/messages", "/messages/query", "/runtime/status")


@pytest.fixture
def api():
    app = FastAPI()
    app.include_router(router)
    key = Mock(
        spec=APIKeyRecord,
        app_type="app",
        app_id="app",
        api_key_prefix="key",
        tenant="t",
        policy='{"allowed_bots":["bot:owner"]}',
    )
    app.dependency_overrides[validate_api_key] = lambda: key

    async def lookup(*, bot_id, owner_id, stage, default_tag, eval_env_id=None):
        if default_tag == "eval-missing":
            raise PaasError(ErrorCode.NOT_FOUND, "no such binding")
        return BotBindingData(
            bot_id=bot_id,
            owner_id=owner_id,
            bot_type="service",
            engine_type="openclaw",
            device_provider="baas",
            device_id=eval_env_id or default_tag or stage,
        )

    plugin = AsyncMock(spec=BotServicePlugin)
    plugin.get_binding.side_effect = lookup
    engine = AsyncMock()
    engine.list_sessions.return_value = []
    engine.get_session.return_value = SessionInfo(session_id="session", bot_id="bot")
    engine.get_session_runtime_status.return_value = SessionRuntimeStatus(
        session_id="session",
        found=False,
        reason="NO_ACTIVE_RUN",
    )
    engine.get_messages.side_effect = lambda session_id, binding_info, context: [
        MessageInfo(
            id="m", session_id=session_id, role="user", content=binding_info.device_id
        )
    ]
    runner = BotRunner(
        BotServiceSelector(Mock(), engine),
        Mock(),
        plugin,
        BotBindingResolver(plugin),
        [],
        Mock(),
        Mock(),
    )
    for route in router.routes:
        for dep in route.dependant.dependencies:
            if dep.name == "bot_runner":
                app.dependency_overrides[dep.call] = lambda: runner
    with TestClient(app) as client:
        yield client, plugin


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize(
    ("eval_env_tag", "query_stage", "stage", "binding_tag"),
    [
        (None, None, "online", None),
        (None, "draft", "draft", None),
        ("eval", None, "eval", "eval"),
        ("default", None, "eval", "default"),
        ("eval_blue", "verify", "eval", "eval_blue"),
        ("eval-blue", None, "eval", "eval-blue"),
    ],
)
def test_session_get_selects_binding(
    api, path, eval_env_tag, query_stage, stage, binding_tag
):
    client, plugin = api
    params = {"bot_id": "bot:owner"}
    if path in ("/runtime/status", "/messages/query"):
        params["session_id"] = "session/part"
    if query_stage is not None:
        params["lifecycle_stage"] = query_stage
    response = client.get(
        URL + path,
        params=params,
        headers={EVAL_ENV_TAG_HEADER: eval_env_tag} if eval_env_tag is not None else {},
    )
    assert response.status_code == 200, response.text
    plugin.get_binding.assert_awaited_once_with(
        bot_id="bot", owner_id="owner", stage=stage, default_tag=binding_tag
    )
    if path in ("/session/messages", "/messages/query"):
        (message,) = response.json()["data"]["messages"]
        assert message["content"] == (binding_tag or stage)
        assert message["session_id"] == params.get("session_id", "session")


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize(
    "eval_env_tag",
    ["", "eval-", "eval_", "eva-x", "eva_x", "evalfoo", "Eval-x", "online"],
)
def test_invalid_eval_env_tag_is_rejected_before_binding_lookup(
    api, path, eval_env_tag
):
    client, plugin = api
    response = client.get(
        URL + path,
        params={"bot_id": "bot:owner", "session_id": "s", "lifecycle_stage": "verify"},
        headers={EVAL_ENV_TAG_HEADER: eval_env_tag},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["header", EVAL_ENV_TAG_HEADER]
    plugin.get_binding.assert_not_called()


@pytest.mark.parametrize("path", ROUTES)
def test_missing_eval_binding_does_not_retry_online(api, path):
    client, plugin = api
    response = client.get(
        URL + path,
        params={"bot_id": "bot:owner", "session_id": "session"},
        headers={EVAL_ENV_TAG_HEADER: "eval-missing"},
    )
    assert response.status_code == 404, response.text
    plugin.get_binding.assert_awaited_once_with(
        bot_id="bot", owner_id="owner", stage="eval", default_tag="eval-missing"
    )


def test_explicit_task_stage_is_not_a_header_tag(api):
    client, plugin = api
    response = client.get(
        URL + "/session/messages",
        params={"bot_id": "bot:owner", "lifecycle_stage": "eval-task"},
    )
    assert response.status_code == 200
    plugin.get_binding.assert_awaited_once_with(
        bot_id="bot", owner_id="owner", stage="eval-task", default_tag=None
    )


def test_runtime_status_retains_query_validation(api):
    client, plugin = api
    response = client.get(
        URL + "/runtime/status",
        params={"bot_id": "bot:owner", "session_id": "s", "lifecycle_stage": "eval"},
        headers={EVAL_ENV_TAG_HEADER: "eval-blue"},
    )
    assert response.status_code == 422
    plugin.get_binding.assert_not_called()


@pytest.mark.parametrize("path", ROUTES)
def test_eval_header_does_not_override_bot_policy(api, path):
    client, plugin = api
    response = client.get(
        URL + path,
        params={"bot_id": "not-granted", "session_id": "s"},
        headers={EVAL_ENV_TAG_HEADER: "eval_blue"},
    )
    assert response.status_code == 403
    plugin.get_binding.assert_not_called()


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("own_bot", [True, False])
def test_tagged_read_with_bot_key_is_scoped_to_its_bot(api, path, own_bot):
    client, plugin = api
    bot_key = Mock(
        spec=APIKeyRecord,
        app_type="bot",
        app_id="bot:owner",
        api_key_prefix="key",
        tenant="t",
    )
    client.app.dependency_overrides[validate_api_key] = lambda: bot_key
    params = {"session_id": "s", "bot_id": "bot:owner" if own_bot else "not-granted"}
    response = client.get(
        URL + path, params=params, headers={EVAL_ENV_TAG_HEADER: "eval-blue"}
    )
    if own_bot:
        assert response.status_code == 200, response.text
        plugin.get_binding.assert_awaited_once_with(
            bot_id="bot", owner_id="owner", stage="eval", default_tag="eval-blue"
        )
    else:
        assert response.status_code == 403
        plugin.get_binding.assert_not_called()


@pytest.mark.parametrize("path", ROUTES)
def test_eval_env_id_selects_exact_lifecycle_for_session_reads(api, path):
    client, plugin = api
    params = {"bot_id": "bot:owner", "session_id": "session"}
    response = client.get(
        URL + path,
        params=params,
        headers={EVAL_ENV_TAG_HEADER: "eval", "X-Eval-Env-Id": "test_env"},
    )
    assert response.status_code == 200, response.text
    plugin.get_binding.assert_awaited_once_with(
        bot_id="bot",
        owner_id="owner",
        stage="eval",
        default_tag="eval",
        eval_env_id="test_env",
    )
