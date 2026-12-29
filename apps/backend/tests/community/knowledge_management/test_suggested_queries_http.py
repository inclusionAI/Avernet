"""KB-scoped reads and refresh admission use the real retrieval access gates."""

import pytest
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.api.knowledge_management_service import (
    KnowledgeManagementServiceProtocol,
)
from fastapi import HTTPException
from injector import CallableProvider

from .test_content_http import content as content


@pytest.fixture(params=["GET", "POST"])
def operation(request, content, world):
    content.injector.binder.bind(
        KnowledgeManagementServiceProtocol, to=CallableProvider(lambda: world.service)
    )
    world.catalog.kb["can_manage"] = False
    method = request.param
    suffix = "/suggested-queries" + ("/refresh" if method == "POST" else "")
    return method, suffix


@pytest.mark.parametrize("wrapped", [None, {}, {"success": True}])
def test_reader_uses_scoped_session_without_client_parameters(
    operation, content, world, wrapped
):
    method, suffix = operation
    status, payload = (
        (200, {"questions": ["What changed?"], "stale": True})
        if method == "GET"
        else (202, {"accepted": False})
    )
    wire = {**payload, "debug": "private", "actor_id": "other"}
    if wrapped is not None:
        payload = {**wrapped, "data": payload}
        wire = {**wrapped, "data": wire, "trace": "private"}
    content.options.update(status=status, body=wire, require_session_context=True)
    result = content.client.request(
        method,
        content.prefix + suffix + "?actor_id=other&kb_id=other&force=true",
        headers={"Cookie": "session=dummy; unrelated=value", "x-user-id": "spoof"},
    )
    assert result.status_code == status
    assert result.json() == payload
    assert result.headers["cache-control"] == "no-store"
    assert world.catalog.calls == [
        ("detail", {"space_id": 1, "kb_id": "kb", "actor_id": "owner"})
    ]
    (upstream,) = content.seen
    assert upstream.method == method
    assert str(upstream.url) == "https://ecb.test/api/v1/knowledge/kb/kb" + suffix
    assert not upstream.content
    assert "x-user-id" not in upstream.headers


@pytest.mark.parametrize(
    "invalid",
    [
        "wrong_status",
        "empty_status",
        "not_object",
        "missing",
        "wrong_type",
        "wrapped_wrong_type",
        "failed_envelope",
        "malformed_flag",
    ],
)
def test_invalid_success_is_not_delivered_or_echoed(operation, content, invalid):
    method, suffix = operation
    reading = method == "GET"
    status = 200 if reading else 202
    valid = (
        {"questions": ["private"], "stale": False} if reading else {"accepted": True}
    )
    malformed = {**valid, "stale": 1} if reading else {"accepted": "true"}
    status, payload = {
        "wrong_status": (202 if reading else 200, valid),
        "empty_status": (204, {}),
        "not_object": (status, [valid]),
        "missing": (status, {}),
        "wrong_type": (status, malformed),
        "wrapped_wrong_type": (status, {"data": malformed}),
        "failed_envelope": (status, {"success": False, "data": valid}),
        "malformed_flag": (status, {"success": 1, "data": valid}),
    }[invalid]
    content.options.update(status=status, body=payload)
    result = content.client.request(method, content.prefix + suffix)
    assert result.status_code == 502
    assert result.json() == {"detail": {"code": "KNOWLEDGE_RESPONSE_INVALID"}}


@pytest.mark.parametrize(
    "questions", ["private", ["private", 1], [None], [{"text": "private"}]]
)
def test_questions_require_an_array_of_strings(content, world, questions):
    content.injector.binder.bind(
        KnowledgeManagementServiceProtocol, to=CallableProvider(lambda: world.service)
    )
    content.options.update(body={"questions": questions, "stale": True})
    result = content.client.get(content.prefix + "/suggested-queries")
    assert result.status_code == 502
    assert "private" not in result.text


@pytest.mark.parametrize(
    "case,status",
    [
        ("anonymous", 401),
        ("nonmember", 403),
        ("session_mismatch", 403),
        ("denied", 403),
        ("pending_delete", 404),
        ("wrong_space", 503),
        ("wrong_kb", 503),
    ],
)
def test_denied_before_provider_content(operation, content, world, case, status):
    method, suffix = operation
    path = content.prefix + suffix
    headers = {}
    if case == "anonymous":

        def deny():
            raise HTTPException(401)

        content.client.app.dependency_overrides[get_current_user] = deny
    elif case == "nonmember":
        path = path.replace("/spaces/1/", "/spaces/2/")
    elif case == "session_mismatch":
        headers["Cookie"] = "test_actor=other"
    elif case == "denied":
        world.catalog.denied = True
    elif case == "pending_delete":
        world.catalog.kb["status"] = "pending_delete"
    elif case == "wrong_space":
        world.catalog.kb["space_id"] = "2"
    elif case == "wrong_kb":
        world.catalog.kb["kb_id"] = "other"
    result = content.client.request(method, path, headers=headers)
    assert result.status_code == status
    assert not content.seen


@pytest.mark.parametrize("status", [401, 403, 404, 503])
def test_native_denial_or_unavailable_is_not_success(operation, content, status):
    method, suffix = operation
    content.options.update(status=status, body={"detail": {"code": "NOT_AVAILABLE"}})
    result = content.client.request(method, content.prefix + suffix)
    assert result.status_code == status
    if status < 500:
        assert result.json() == {"detail": {"code": "NOT_AVAILABLE"}}
    assert len(content.seen) == 1


def test_refresh_rejects_generation_inputs(content, world):
    content.injector.binder.bind(
        KnowledgeManagementServiceProtocol, to=CallableProvider(lambda: world.service)
    )
    result = content.client.post(
        content.prefix + "/suggested-queries/refresh",
        json={"actor_id": "other", "prompt": "custom", "force": True},
    )
    assert result.status_code == 422
    assert not content.seen
