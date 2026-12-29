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


@pytest.mark.parametrize("wrapped", [False, True])
def test_reader_uses_scoped_session_without_client_parameters(
    operation, content, world, wrapped
):
    method, suffix = operation
    status, payload = (
        (200, {"questions": ["What changed?"], "stale": True})
        if method == "GET"
        else (202, {"accepted": False})
    )
    if wrapped:
        payload = {"data": payload}
    content.options.update(status=status, body=payload, require_session_context=True)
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


@pytest.mark.parametrize("status", [403, 404, 503])
def test_native_denial_or_unavailable_is_not_success(operation, content, status):
    method, suffix = operation
    content.options.update(status=status, body={"detail": {"code": "NOT_AVAILABLE"}})
    result = content.client.request(method, content.prefix + suffix)
    assert result.status_code == status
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
