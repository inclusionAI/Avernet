"""Production DI uses current KB Owners, without personal browser credentials."""

import json

import httpx
import pytest
from injector import Module

from agentclaw.community.adapters.knowledge_platform.catalog import EcbKnowledgeClient
from agentclaw.community.adapters.knowledge_platform.config import (
    KnowledgeIntegrationConfig,
)
from agentclaw.community.core.config.sofa import sofa_config
from agentclaw.community.core.knowledge_management.automation.types import (
    AutomationGrantAccess,
)
from agentclaw.community.core.knowledge_management.automation.executor import (
    KnowledgeAutomationExecutor,
)
from agentclaw.community.core.repository.protocols.knowledge_automation import (
    KnowledgeAutomationRepository,
)
from agentclaw.community.core.spaces.repository.models import SpaceMemberModel
from agentclaw.community.di import DeployProfile, build_injector
from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.di.config import TaskQueueConfig
from tests.community.knowledge_management.test_auto_authorization import (
    system as system,
    create,
    enable,
    fill_payload,
)


@pytest.fixture
def connected(system, monkeypatch):
    s = system
    monkeypatch.setitem(
        vars(sofa_config),
        "user_config",
        {
            "bot_knowledge_lifecycle": {"capture_enabled": True},
            "knowledge_management": {
                "enabled": True,
                "space_tenant": "automation-test",
            },
        },
    )
    with s.db.orm_session() as session:
        session.add(
            SpaceMemberModel(
                space_id=1,
                env="dev",
                user_id="reader",
                role="MEMBER",
                status="ACTIVE",
                created_by="reader",
            )
        )
    requests, values = [], {}
    owner = {"value": "070267"}

    def handle(request):
        requests.append(request)
        assert (
            "cookie" not in request.headers and "authorization" not in request.headers
        )
        path = request.url.path
        if path.endswith("/knowledge-bases/kb-a"):
            assert request.url.params["actor_staff_no"] == "reader"
            return httpx.Response(
                200, json={"kb_id": "kb-a", "owner_staff_no": owner["value"]}
            )
        if path.endswith("/knowledge-bases"):
            assert request.url.params["actor_staff_no"] == "reader"
            return httpx.Response(
                200,
                json={
                    "space_id": "1",
                    "knowledge_bases": [
                        {"kb_id": "kb-a", "owner_staff_no": owner["value"]}
                    ],
                    "next_cursor": None,
                },
            )
        body = json.loads(request.content)
        assert body["actor_staff_no"] == owner["value"]
        if path.endswith("/bot-authorization-states"):
            return httpx.Response(
                200,
                json={
                    "kb_id": "kb-a",
                    "platform": "automation-test",
                    "platform_env": "dev",
                    "items": [
                        {
                            **target,
                            **values.get(
                                (target["bot_id"], target["user_id"]),
                                {"granted": False, "revision": 0},
                            ),
                        }
                        for target in body["targets"]
                    ],
                },
            )
        bot = path.rsplit("/", 1)[-1]
        key = bot, body["user_id"]
        old = values.get(key, {"revision": 0})
        assert body["expected_revision"] == old["revision"]
        values[key] = {"granted": body["granted"], "revision": old["revision"] + 1}
        return httpx.Response(
            200, json={"bot_id": bot, "user_id": body["user_id"], **values[key]}
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        remote = EcbKnowledgeClient(
            "https://knowledge.example",
            KnowledgeIntegrationConfig(enabled=True),
            client=client,
        )

        class Boundaries(Module):
            def configure(self, binder):
                binder.bind(DatabasePlugin, to=s.db)
                binder.bind(TaskQueueConfig, to=TaskQueueConfig(app="test-auto"))
                binder.bind(EcbKnowledgeClient, to=remote)

        graph = build_injector(profile=DeployProfile.TEST, extra_modules=[Boundaries()])
        assert graph.get(KnowledgeAutomationRepository).app == "test-auto"
        yield s, graph, requests, values, owner


def test_default_di_fills_as_current_owner_once_per_library(connected):
    s, graph, requests, values, owner = connected
    for n in range(45):
        create(s, name=f"bot-{n}", captured=False)
    value = enable(s)
    graph.get(KnowledgeAutomationExecutor).fill(fill_payload(s, value))
    assert len(values) == 45 and all(row["granted"] for row in values.values())
    assert sum(r.url.path.endswith("/knowledge-bases/kb-a") for r in requests) == 1
    assert sum(r.method == "PUT" for r in requests) == 45
    owner["value"] = "new-kb-owner"
    requests.clear()
    graph.get(KnowledgeAutomationExecutor).fill(fill_payload(s, value))
    assert sum(r.method == "PUT" for r in requests) == 0
    assert sum(r.url.path.endswith("/knowledge-bases/kb-a") for r in requests) == 1


def test_off_retains_existing_grants_and_does_not_call_ecb(connected):
    s, graph, requests, values, _owner = connected
    create(s, captured=False)
    value = enable(s)
    executor = graph.get(KnowledgeAutomationExecutor)
    executor.fill(fill_payload(s, value))
    enable(s, enabled=False, revision=1, op="off")
    requests.clear()
    executor.fill(fill_payload(s, value))
    assert requests == []
    assert values[("bot", "owner")]["granted"] is True


def test_catalog_preserves_current_owner_for_exit_without_detail_fanout(connected):
    _s, graph, requests, _values, owner = connected
    page = graph.get(AutomationGrantAccess).catalog(space_id=1, cursor="", limit=20)
    assert page == {
        "items": [{"kb_id": "kb-a", "owner_id": owner["value"]}],
        "next_cursor": None,
    }
    assert len(requests) == 1


def test_no_active_space_member_does_not_make_http_request(connected):
    s, graph, requests, _values, _owner = connected
    with s.db.orm_session() as session:
        session.query(SpaceMemberModel).update({SpaceMemberModel.status: "INACTIVE"})
    with pytest.raises(KnowledgeManagementError, match="SPACE_MEMBER_REQUIRED"):
        graph.get(AutomationGrantAccess).owner(space_id=1, kb_id="kb-a")
    assert requests == []


def test_metadata_reader_is_fenced_by_tenant_environment_and_space(connected):
    from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

    s, graph, requests, _values, _owner = connected
    access = graph.get(AutomationGrantAccess)
    with avernet_tenant_scope("other-tenant"):
        with pytest.raises(KnowledgeManagementError, match="SPACE_MEMBER_REQUIRED"):
            access.owner(space_id=1, kb_id="kb-a")
    with s.db.orm_session() as session:
        session.query(SpaceMemberModel).update({SpaceMemberModel.env: "prod"})
    with pytest.raises(KnowledgeManagementError, match="SPACE_MEMBER_REQUIRED"):
        access.owner(space_id=1, kb_id="kb-a")
    with pytest.raises(KnowledgeManagementError, match="SPACE_MEMBER_REQUIRED"):
        access.owner(space_id=2, kb_id="kb-a")
    assert requests == []
