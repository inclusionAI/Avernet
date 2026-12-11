"""Search forwards provider-owned JSON without pinning its response schema."""

import json
from types import SimpleNamespace

import pytest
from agentclaw.community.api.knowledge_management_service import (
    KnowledgeManagementServiceProtocol,
)
from agentclaw.community.kernel.knowledge import KnowledgeError
from injector import CallableProvider

from .test_content_http import content as content


@pytest.fixture
def search(content):
    world = content
    world.details = []

    def detail(**kwargs):
        world.details.append(kwargs)
        if world.options.get("deny_kb") or kwargs["kb_id"] != "kb":
            raise KnowledgeError("KNOWLEDGE_REMOTE_ACCESS_DENIED", 403)
        return {"kb_id": "kb", "space_id": "1", "can_manage": False}

    existing = world.injector.get(KnowledgeManagementServiceProtocol)
    service = SimpleNamespace(authorize_space=existing.authorize_space, detail=detail)
    world.injector.binder.bind(
        KnowledgeManagementServiceProtocol, to=CallableProvider(lambda: service)
    )
    return world


@pytest.mark.parametrize(
    "payload",
    [
        {"topics": [], "segments": [], "facts": [], "graph": {}},
        {"passages": [{"new_shape": {"value": None}}], "warnings": ["partial"]},
        [{"future": [1, True, {"nested": "证据"}]}],
    ],
)
def test_search_preserves_schema_and_request_context(search, payload):
    world = search
    world.options.update(body=payload, require_session_context=True)
    body = {"query": "如何接入知识库？", "top_k": {"segment": 5}, "rerank": True}
    response = world.client.post(
        world.prefix + "/search",
        json=body,
        headers={"Cookie": "session=dummy; arbitrary=secret", "x-user-id": "spoof"},
    )
    assert response.status_code == 200
    assert response.json() == payload
    assert (
        response.content
        == json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    )
    assert world.details == [{"space_id": 1, "kb_id": "kb", "actor_id": "owner"}]
    assert len(world.seen) == 1
    request = world.seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://ecb.test/api/v1/knowledge/kb/kb/search"
    assert json.loads(request.content) == body
    assert request.headers["cookie"] == "session=dummy"
    assert "x-user-id" not in request.headers
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers


def test_query_only_keeps_upstream_defaults(search):
    response = search.client.post(search.prefix + "/search", json={"query": "question"})
    assert response.status_code == 200
    assert json.loads(search.seen[0].content) == {"query": "question"}


def test_search_denies_missing_login(search):
    from agentclaw.community.adapters.http.auth.dependencies import get_current_user
    from fastapi import HTTPException

    def deny():
        raise HTTPException(401, detail="login required")

    search.client.app.dependency_overrides[get_current_user] = deny
    response = search.client.post(
        search.prefix + "/search?actor_id=spoof", json={"query": "question"}
    )
    assert response.status_code == 401
    assert not search.seen


@pytest.mark.parametrize("denial", ["deny", "deny_kb"])
def test_search_denies_access_before_retrieval(search, denial):
    search.options[denial] = True
    response = search.client.post(search.prefix + "/search", json={"query": "question"})
    assert response.status_code == 403
    assert not search.seen


def test_search_rejects_substituted_kb(search):
    response = search.client.post(
        search.prefix.replace("/kb", "/other-kb") + "/search",
        json={"query": "question"},
    )
    assert response.status_code == 403
    assert not search.seen


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"query": ""},
        {"query": " \n"},
        {"query": 1},
        {"query": "x" * 4097},
        {"query": "q", "top_k": {"segment": 0}},
        {"query": "q", "top_k": {"fact": 101}},
        {"query": "q", "mode": "unknown"},
        {"query": "q", "actor_id": "other"},
        {"query": "q", "tenant_id": "other"},
        {"query": "q", "evaluation_trace": True},
    ],
)
def test_search_rejects_invalid_or_privileged_inputs(search, body):
    response = search.client.post(search.prefix + "/search", json=body)
    assert response.status_code == 422
    assert not search.seen


@pytest.mark.parametrize("status", [401, 403, 404, 409, 422, 503])
def test_search_keeps_existing_errors(search, status):
    payload = {"detail": {"code": "UPSTREAM_FAILURE"}}
    search.options.update(status=status, body=payload)
    response = search.client.post(search.prefix + "/search", json={"query": "question"})
    assert response.status_code == status
    if status < 500:
        assert response.json() == payload
    else:
        assert response.json() == {
            "detail": {"code": "KNOWLEDGE_DEPENDENCY_UNAVAILABLE"}
        }


def test_search_uses_real_read_only_scope_policy(content, world):
    world.catalog.kb["can_manage"] = False
    content.injector.binder.bind(
        KnowledgeManagementServiceProtocol,
        to=CallableProvider(lambda: world.service),
    )
    result = content.client.post(content.prefix + "/search", json={"query": "q"})
    assert result.status_code == 200
    assert world.catalog.calls == [
        ("detail", {"space_id": 1, "kb_id": "kb", "actor_id": "owner"})
    ]
    assert len(content.seen) == 1
    world.catalog.kb["space_id"] = "2"
    denied = content.client.post(content.prefix + "/search", json={"query": "q"})
    assert denied.status_code == 503
    assert denied.json() == {"detail": {"code": "KNOWLEDGE_CATALOG_INVALID"}}
    assert len(content.seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        b'{ "z": 1e+00, "a": "\\u4e2d", "future": {"value": null} }\n',
        b'[ {"new_shape": [ true, false, 0.000 ]} ]\n',
    ],
)
async def test_search_retains_noncanonical_json_bytes(content, raw):
    import httpx
    from agentclaw.community.adapters.knowledge_platform.content import (
        RemoteKnowledgeContentService,
    )
    from agentclaw.community.adapters.knowledge_platform.content_client import (
        EcbKnowledgeContentClient,
    )
    from agentclaw.community.kernel.knowledge_content import ContentAccess
    from agentclaw.community.plugins.http_client import AsyncHttpxClient

    transport = AsyncHttpxClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=raw))
    )
    original = content.injector.get(EcbKnowledgeContentClient)
    remote = RemoteKnowledgeContentService(
        EcbKnowledgeContentClient(original.remote, transport)
    )
    try:
        reply = await remote.search(
            kb_id="kb", access=ContentAccess("owner", {}), body={"query": "q"}
        )
        assert reply.status == 200
        assert reply.body == raw
    finally:
        await transport.aclose()
