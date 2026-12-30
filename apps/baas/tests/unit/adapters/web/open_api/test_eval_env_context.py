"""The evaluation context is internal; HTTP clients still send separate headers."""

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from secbaas.community.adapters.web.routers.open_api.dependencies import (
    get_bot_message_rate_limit_service,
    validate_api_key,
)
from secbaas.community.adapters.web.routers.open_api.message_router import (
    router as messages,
)
from secbaas.community.adapters.web.routers.open_api.session_router import (
    router as sessions,
)
from secbaas.community.api.api_gateway import APIKeyRecord
from secbaas.community.api.bot_runtime import BotRunAbortResult
from secbaas.community.api.eval_env import EvalEnvContext
from secbaas.community.api.message_rate_limit import MessageRateLimitAdmissionOutcome
from secbaas.community.plugins.eval_env.real._real_session_log import RealEvalSessionLog


def test_context_keeps_environment_id_separate_from_observation_root():
    context = EvalEnvContext(env_id="env_1")
    assert context.default_tag is None and context.effective_tag == "eval"
    assert context.to_metadata() == {
        "default_tag": "eval",
        "eval_env_id": "env_1",
        "bot_options": {"lifecycle_stage": "eval"},
    }
    assert EvalEnvContext().to_metadata() == {}


@pytest.fixture
def api():
    app = FastAPI()
    key = Mock(
        spec=APIKeyRecord,
        app_type="app",
        app_id="app",
        tenant="test",
        api_key_prefix="key",
        policy='{"allowed_bots":["bot:owner"]}',
    )
    app.dependency_overrides[validate_api_key] = lambda: key

    class _AllowAllAdmission:
        async def admit(self, *, bot_id: str) -> MessageRateLimitAdmissionOutcome:
            return MessageRateLimitAdmissionOutcome(allowed=True)

    app.dependency_overrides[get_bot_message_rate_limit_service] = _AllowAllAdmission
    runner = AsyncMock()
    runner.get_result = Mock(
        return_value=Mock(
            run_id="message",
            bot_id="bot:owner",
            api_key_prefix="key",
            result_extra=None,
            metadata={
                "session_id": "shared",
                **EvalEnvContext("eval", "env_1").to_metadata(),
            },
        )
    )
    runner.abort_by_run_id.return_value = BotRunAbortResult(
        aborted=True, aborted_run_ids=["message"]
    )
    runner.deliver_message.return_value = ("message", "session")
    runner.list_sessions.return_value = []

    runner.deliver_message_stream.return_value = ("message", "session", AsyncMock())
    for router in (sessions, messages):
        app.include_router(router)
        for route in router.routes:
            for dep in route.dependant.dependencies:
                if dep.name in ("bot_runner", "bot_run_abort_service"):
                    app.dependency_overrides[dep.call] = lambda: runner
                elif dep.name == "eval_session_log":
                    app.dependency_overrides[dep.call] = lambda: RealEvalSessionLog()
                elif dep.name == "converter_factory":
                    app.dependency_overrides[dep.call] = lambda: Mock()
    with TestClient(app) as client:
        yield client, runner


ABORT = "/openapi/v1/messages/message/abort"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Eval-Env-Id": "env_1"},
        {"X-Agentclaw-Default-Tag": "eval", "X-Eval-Env-Id": "env_1"},
        {"X-Eval-Id": "eval-root"},
        {"X-Eval-Id": "eval-root", "X-Eval-Env-Id": "env_1"},
    ],
)
def test_abort_accepts_matching_or_omitted_environment_headers(api, headers):
    client, runner = api
    response = client.post(ABORT, headers=headers)
    assert response.status_code == 200 and response.json()["data"]["aborted"]
    runner.abort_by_run_id.assert_awaited_once_with("bot:owner", "message")


@pytest.mark.parametrize(
    "headers,status",
    [
        ({"X-Eval-Env-Id": "env_2"}, 400),
        ({"X-Agentclaw-Default-Tag": "default", "X-Eval-Env-Id": "env_1"}, 400),
        ({"X-Agentclaw-Default-Tag": "eval-private", "X-Eval-Env-Id": "env_1"}, 400),
        ({"X-Eval-Env-Id": "invalid!"}, 422),
        ({"X-Agentclaw-Default-Tag": "online"}, 400),
        ([("X-Eval-Env-Id", "env_1"), ("X-Eval-Env-Id", "env_2")], 400),
    ],
)
def test_abort_rejects_conflicting_or_invalid_environment_before_cancellation(
    api, headers, status
):
    client, runner = api
    assert client.post(ABORT, headers=headers).status_code == status
    runner.abort_by_run_id.assert_not_awaited()


def test_abort_checks_message_ownership_before_environment_and_never_retargets_production(
    api,
):
    client, runner = api
    record = runner.get_result.return_value
    record.api_key_prefix = "another-key"
    for env_id in ("env_2", "env!"):
        response = client.post(ABORT, headers={"X-Eval-Env-Id": env_id})
        assert response.status_code == 200 and response.json()["data"] is None
    record.api_key_prefix = "key"
    record.metadata = {"session_id": "shared"}
    assert client.post(ABORT, headers={"X-Eval-Env-Id": "env_1"}).status_code == 400
    runner.abort_by_run_id.assert_not_awaited()


def test_abort_accepts_default_main_without_an_explicit_lifecycle(api):
    client, runner = api
    runner.get_result.return_value.metadata = {
        "session_id": "shared",
        **EvalEnvContext("default").to_metadata(),
    }
    assert (
        client.post(ABORT, headers={"X-Agentclaw-Default-Tag": "default"}).status_code
        == 200
    )
    runner.abort_by_run_id.assert_awaited_once_with("bot:owner", "message")


@pytest.mark.parametrize(
    "tag", ["online", "verify", "draft", "eval-v2", "eval-p-old", "eval-c-old"]
)
def test_abort_keeps_matching_message_tag_on_the_original_path(api, tag):
    client, runner = api
    runner.get_result.return_value.metadata = {
        "session_id": "shared",
        "default_tag": tag,
        "bot_options": {"lifecycle_stage": "eval" if tag.startswith("eval-") else tag},
    }
    headers = {"X-Agentclaw-Default-Tag": tag}
    assert client.post(ABORT, headers=headers).status_code == 200
    runner.abort_by_run_id.assert_awaited_once_with("bot:owner", "message")
    headers["X-Eval-Env-Id"] = "env_1"
    assert client.post(ABORT, headers=headers).status_code == 400
    runner.abort_by_run_id.assert_awaited_once()


@pytest.mark.parametrize("tag", ["online", "verify", "draft"])
def test_abort_accepts_matching_legacy_stage_without_a_stored_tag(api, tag):
    client, runner = api
    metadata = {"session_id": "shared"}
    if tag != "online":
        metadata["bot_options"] = {"lifecycle_stage": tag}
    runner.get_result.return_value.metadata = metadata
    assert (
        client.post(ABORT, headers={"X-Agentclaw-Default-Tag": tag}).status_code == 200
    )
    runner.abort_by_run_id.assert_awaited_once_with("bot:owner", "message")


@pytest.mark.parametrize("model", ["MessageRequest", "StreamMessageRequest"])
def test_message_schema_documents_eval_id_only_inside_metadata(api, model):
    client, _ = api
    fields = client.app.openapi()["components"]["schemas"][model]["properties"]
    assert "eval_env_id" not in fields
    description = fields["metadata"]["description"]
    assert "eval_env_id" in description and "X-Eval-Env-Id" in description


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("env_id", ["env!", "env a", " env", "env ", "", "x" * 33])
def test_message_rejects_malformed_environment_id_before_dispatch(api, stream, env_id):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    response = client.post(
        url,
        json={"bot_id": "bot:owner", "message": "hello"},
        headers={"X-Eval-Env-Id": env_id},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Invalid evaluation environment ID"
    runner.deliver_message.assert_not_awaited()
    runner.deliver_message_stream.assert_not_awaited()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "body,headers",
    [
        ({"metadata": {"eval_env_id": "env_1"}}, {}),
        ({"metadata": {"eval_env_id": "env_2"}}, {"X-Eval-Env-Id": "env_1"}),
        ({"metadata": {"bot_options": None}}, {"X-Eval-Env-Id": "env_1"}),
        ({"metadata": {"biz_scene": "rsi_eval"}}, {"X-Eval-Env-Id": "env_1"}),
        (
            {"metadata": {"user_id": "caller", "caller_token": "test-only"}},
            {"X-Eval-Env-Id": "env_1"},
        ),
        (
            {"metadata": {"user_id": "caller", "iam_token": "test-only"}},
            {"X-Eval-Env-Id": "env_1"},
        ),
    ],
)
def test_message_rejects_invalid_environment_before_dispatch(
    api, stream, body, headers
):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    payload = {"bot_id": "bot:owner", "message": "hello", **body}
    assert client.post(url, json=payload, headers=headers).status_code == 400
    runner.deliver_message.assert_not_awaited()
    runner.deliver_message_stream.assert_not_awaited()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "metadata,headers",
    [
        ({"user_id": "user"}, {"X-Eval-Env-Id": "env_1"}),
        ({"user_id": "caller", "caller_token": "test-only"}, {}),
        ({"user_id": "caller", "iam_token": "test-only"}, {}),
    ],
)
def test_message_forwards_nonconflicting_caller_metadata(
    api, stream, metadata, headers
):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    payload = {"bot_id": "bot:owner", "message": "hello", "metadata": metadata}
    assert client.post(url, json=payload, headers=headers).status_code == 200
    send = runner.deliver_message_stream if stream else runner.deliver_message
    forwarded = send.await_args.kwargs["metadata"]
    assert metadata.items() <= forwarded.items()
    assert forwarded.get("eval_env_id") == headers.get("X-Eval-Env-Id")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("tag", ["eval", "default", "verify"])
def test_top_level_id_does_not_override_tag_only_routing(api, stream, tag):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    response = client.post(
        url,
        json={"bot_id": "bot:owner", "message": "hello", "eval_env_id": "ignored"},
        headers={"X-Agentclaw-Default-Tag": tag},
    )
    assert response.status_code == 200, response.text
    send = runner.deliver_message_stream if stream else runner.deliver_message
    metadata = send.await_args.kwargs["metadata"]
    assert "eval_env_id" not in metadata
    assert metadata["default_tag"] == tag
    assert metadata["bot_options"]["lifecycle_stage"] == (
        "verify" if tag == "verify" else "eval"
    )


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("env_id", ["A", "env_1", "Env-" + "9" * 28])
def test_message_header_alone_injects_environment_into_metadata(api, stream, env_id):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    response = client.post(
        url,
        json={"bot_id": "bot:owner", "message": "hello"},
        headers={"X-Eval-Env-Id": env_id},
    )
    assert response.status_code == 200, response.text
    if stream:
        assert "event: error" not in response.text
    send = runner.deliver_message_stream if stream else runner.deliver_message
    assert send.await_args.kwargs["metadata"] == {
        "eval_env_id": env_id,
        "default_tag": "eval",
        "bot_options": {"lifecycle_stage": "eval"},
        **({"stream": "true"} if stream else {}),
    }


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("echo_id", [False, True])
def test_message_context_preserves_options_and_eval_root(api, stream, echo_id):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    payload = {
        "bot_id": "bot:owner",
        "message": "hello",
        "metadata": {
            "default_tag": "default",
            **({"eval_env_id": "env_1"} if echo_id else {}),
            "bot_options": {"other": True},
        },
    }
    response = client.post(
        url, json=payload, headers={"X-Eval-Id": "eval-root", "X-Eval-Env-Id": "env_1"}
    )
    assert response.status_code == 200, response.text
    send = runner.deliver_message_stream if stream else runner.deliver_message
    meta = send.await_args.kwargs["metadata"]
    assert (meta["eval_id"], meta["eval_env_id"], meta["default_tag"]) == (
        "eval-root",
        "env_1",
        "default",
    )
    assert meta["bot_options"] == {"other": True, "lifecycle_stage": "eval"}
    assert (
        client.post(
            url,
            json=payload,
            headers={"X-Eval-Env-Id": "env_1", "X-Agentclaw-Default-Tag": "eval"},
        ).status_code
        == 400
    )
    send.assert_awaited_once()


@pytest.mark.parametrize("stream", [False, True])
def test_message_without_selector_keeps_legacy_metadata_and_extra_fields(api, stream):
    client, runner = api
    url = "/openapi/v1/messages" + ("/stream" if stream else "")
    metadata = {"session_id": "s", "client_key": "value"}
    payload = {
        "bot_id": "bot:owner",
        "message": "hello",
        "other": 1,
        "eval_env_id": "ignored",
        "metadata": metadata,
    }
    assert client.post(url, json=payload).status_code == 200
    send = runner.deliver_message_stream if stream else runner.deliver_message
    assert send.await_args.kwargs["metadata"] == {
        **metadata,
        **({"stream": "true"} if stream else {}),
    }


def test_legacy_message_tag_is_not_a_session_read_tag(api):
    client, runner = api
    headers = {"X-Agentclaw-Default-Tag": "verify"}
    payload = {"bot_id": "bot:owner", "message": "hello"}
    assert (
        client.post("/openapi/v1/messages", json=payload, headers=headers).status_code
        == 200
    )
    assert (
        runner.deliver_message.await_args.kwargs["metadata"]["bot_options"][
            "lifecycle_stage"
        ]
        == "verify"
    )
    assert (
        client.get(
            "/openapi/v1/sessions", params={"bot_id": "bot:owner"}, headers=headers
        ).status_code
        == 422
    )
    runner.list_sessions.assert_not_called()


def test_session_context_infers_eval_only_with_a_lifecycle_id(api):
    client, runner = api
    url = "/openapi/v1/sessions"
    params = {"bot_id": "bot:owner", "lifecycle_stage": "draft"}
    headers = {"X-Eval-Env-Id": "env_1"}
    assert client.get(url, params=params, headers=headers).status_code == 200
    assert runner.list_sessions.await_args.kwargs["metadata"] == {
        "bot_options": {"lifecycle_stage": "eval"},
        "default_tag": "eval",
        "eval_env_id": "env_1",
    }
    headers["X-Agentclaw-Default-Tag"] = "eval-private"
    assert client.get(url, params=params, headers=headers).status_code == 400
    runner.list_sessions.assert_awaited_once()
