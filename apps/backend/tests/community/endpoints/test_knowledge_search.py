"""Registered search cases keep real routing, scope policy and service wiring."""

import json

import httpx
from agentclaw.community.adapters.knowledge_platform.content import (
    RemoteKnowledgeContentService,
)
from agentclaw.community.adapters.knowledge_platform.content_ports import (
    AsyncContentTransport,
)
from agentclaw.community.api.knowledge_content_service import (
    KnowledgeContentServiceProtocol,
)
from agentclaw.community.plugins.http_client import AsyncHttpxClient
from injector import InstanceProvider

from tests.community.endpoints.test_knowledge_management import ACTOR, KB, _seed_enabled
from tests.community.factories.access import make_staff_user
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_RAW = b'{ "passages": [{"future": [true, null, 1e+00]}], "label": "\\u4e2d" }\n'
_QUERY = {"query": "question"}


class _SearchWire(httpx.MockTransport):
    def __init__(self, status=200):
        self.calls = []
        self.status = status
        super().__init__(self.answer)

    def answer(self, request):
        self.calls.append(request)
        assert request.method == "POST"
        assert request.url.path == "/api/v1/knowledge/kb/kb/search"
        assert not request.url.query
        assert json.loads(request.content) == _QUERY
        assert request.headers["X-Test-Session"] == "fixture"
        return httpx.Response(
            self.status,
            content=_RAW if self.status == 200 else b'{"detail":"KB_ACCESS_DENIED"}',
            headers={"content-type": "application/json"},
        )


def _seed(world, status=200):
    _seed_enabled(world)
    wire = _SearchWire(status)
    world.injector.binder.bind(_SearchWire, to=InstanceProvider(wire))
    world.injector.binder.bind(
        AsyncContentTransport, to=InstanceProvider(AsyncHttpxClient(transport=wire))
    )


def _denied(world):
    _seed(world, 403)


def _outsider(world):
    _seed(world)
    make_staff_user(world, user_id="search-outsider")


def _called(response, world):
    service = world.get(KnowledgeContentServiceProtocol)
    assert isinstance(service, RemoteKnowledgeContentService)
    assert service.client.transport is world.get(AsyncContentTransport)
    assert len(world.get(_SearchWire).calls) == 1
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    if response.status_code == 200:
        assert response.content == _RAW


def _not_called(response, world):
    assert world.get(_SearchWire).calls == []


for scenario, actor, seed, body, expect, assertion in (
    (
        "search_preserves_provider_json_bytes",
        ACTOR,
        _seed,
        _QUERY,
        ExpectSuccess(json_equals=json.loads(_RAW)),
        _called,
    ),
    (
        "search_native_acl_denial",
        ACTOR,
        _denied,
        _QUERY,
        ExpectError(status=403, json_contains={"detail": "KB_ACCESS_DENIED"}),
        _called,
    ),
    (
        "search_space_member_gate",
        "search-outsider",
        _outsider,
        _QUERY,
        ExpectError(
            status=403, json_contains={"detail": {"code": "SPACE_MEMBER_REQUIRED"}}
        ),
        _not_called,
    ),
    (
        "search_rejects_blank_query",
        ACTOR,
        _seed,
        {"query": " \n"},
        ExpectError(status=422),
        _not_called,
    ),
):
    endpoint_test(
        method="POST",
        path=KB + "/search",
        scenario=scenario,
        input=CaseInput(
            path_params={"space_id": 1, "kb_id": "kb"},
            headers={"x-user-id": actor, "cookie": "test_session=fixture"},
            json_body=body,
        ),
        seed=seed,
        expect=expect,
        extra_assertions=(assertion,),
    )(lambda: None)
