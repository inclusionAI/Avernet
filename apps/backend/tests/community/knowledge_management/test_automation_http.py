"""Real HTTP -> production DI/services/repository -> controlled provider only."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import InstanceProvider, Module

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.knowledge_management.router import router
from agentclaw.community.api.knowledge_automation_service import (
    KnowledgeAutoAuthorizationServiceProtocol,
)
from agentclaw.community.core.config.sofa import sofa_config
from agentclaw.community.core.knowledge_management.automation.tasks import (
    KnowledgePolicyFillRegistration,
)
from agentclaw.community.core.knowledge_management.automation.types import (
    AutomationGrantAccess,
)
from agentclaw.community.core.knowledge_management.ports import KnowledgeCatalog
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository as BotRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.platform import (
    TaskQueueRepositoryProtocol,
)
from agentclaw.community.core.space_knowledge.bot_authorization_tasks import (
    BotKnowledgeLifecycleRegistration,
)
from agentclaw.community.core.spaces.repository.models import SpaceMemberModel
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.worker import TaskWorker
from agentclaw.community.di import DeployProfile, build_injector
from agentclaw.community.di.config import TaskQueueConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.space_knowledge import (
    SpaceKnowledgeProvider,
    SpaceKnowledgeSync,
    SyncedSpace,
)
from tests.community.knowledge_management.conftest import fact
from tests.community.knowledge_management.test_auto_authorization import (
    system as system,
)


@pytest.fixture
def integrated(system, monkeypatch):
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
                user_id="human",
                role="ADMIN",
                status="ACTIVE",
                created_by="human",
            )
        )
    catalog = Mock()
    catalog.detail.return_value = fact("kb-a", status="active", created_by="human")
    sync, assets = Mock(), Mock()
    sync.get_context.return_value = SyncedSpace("1", "dev", 1)
    assets.get.return_value = SimpleNamespace(state=SimpleNamespace(created_by="human"))

    class ExternalBoundaries(Module):
        def configure(self, binder):
            binder.bind(DatabasePlugin, to=s.db)
            binder.bind(TaskQueueConfig, to=TaskQueueConfig(app="test-auto"))
            binder.bind(AutomationGrantAccess, to=InstanceProvider(s.gateway))
            binder.bind(KnowledgeCatalog, to=InstanceProvider(catalog))
            binder.bind(SpaceKnowledgeProvider, to=InstanceProvider(assets))
            binder.bind(SpaceKnowledgeSync, to=InstanceProvider(sync))

    graph = build_injector(
        profile=DeployProfile.TEST, extra_modules=[ExternalBoundaries()]
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id="SSO", staffId="human", operatorName="Human"
    )
    attach_injector(app, graph)
    return SimpleNamespace(
        s=s, graph=graph, app=app, catalog=catalog, assets=assets, sync=sync
    )


def test_real_di_policy_http_and_cas(integrated):
    w = integrated
    assert (
        w.graph.get(KnowledgeAutoAuthorizationServiceProtocol).__class__.__name__
        == "KnowledgeAutoAuthorizationService"
    )
    with TestClient(w.app) as client:
        url = "/api/knowledge/spaces/1/knowledge-bases/kb-a/auto-authorization"
        initial = client.get(url)
        assert initial.status_code == 200, initial.text
        assert (
            initial.json()["enabled"] is False and initial.json()["can_change"] is True
        )
        response = client.put(
            url, json={"enabled": True, "expected_revision": 0, "operation_id": "click"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["execution_status"] == "pending"
        assert (
            client.put(
                url,
                json={
                    "enabled": False,
                    "expected_revision": 0,
                    "operation_id": "stale",
                },
            ).status_code
            == 409
        )
        assert (
            client.put(
                url,
                json={"enabled": "true", "expected_revision": 1, "operation_id": "bad"},
            ).status_code
            == 422
        )
        w.catalog.detail.return_value["status"] = "pending_delete"
        assert client.get(url).json()["can_change"] is False
        assert (
            client.put(
                url,
                json={
                    "enabled": False,
                    "expected_revision": 1,
                    "operation_id": "pending",
                },
            ).status_code
            == 403
        )
    assert w.assets.get.call_count > 0 and w.sync.get_context.call_count > 0
    assert w.catalog.detail.call_count > 0
    assert w.s.gateway.calls == []  # policy writes are not synchronous grants


@pytest.mark.asyncio
async def test_real_di_source_worker_dispatch_reaches_selected_gateway(integrated):
    w = integrated
    graph, s = w.graph, w.s
    await graph.get(BotKnowledgeLifecycleRegistration).bootstrap()
    await graph.get(KnowledgePolicyFillRegistration).bootstrap()
    assert graph.get(HandlerRegistry).get("bot_knowledge_policy_fill") is not None
    policy = graph.get(KnowledgeAutoAuthorizationServiceProtocol).set_policy(
        space_id=1,
        kb_id="kb-a",
        actor_id="human",
        enabled=True,
        expected_revision=0,
        operation_id="worker",
    )
    graph.get(BotRepositoryProtocol).insert(
        {
            "bot_id": "worker-bot",
            "owner_id": "owner",
            "entity_id": "worker-entity",
            "entity_type": "staff",
            "creator_id": "owner",
            "space_id": 1,
            "env": "dev",
        }
    )
    repo = graph.get(TaskQueueRepositoryProtocol)
    worker = graph.get(TaskWorker)
    # Exercise actual queue claiming and Worker outcome persistence, without
    # starting unrelated application lifecycle consumers.
    for _ in range(5):
        records = repo.claim_batch(
            env="dev",
            app="test-auto",
            worker_id=worker._worker_id,
            limit=20,
            lease_seconds=60,
        )
        for record in records:
            await worker._run_one(record)
        if s.repo.execution_status(policy["task_id"]) == "completed":
            break
        await asyncio.sleep(0.6)
    assert s.gateway.values[("kb-a", "worker-bot", "owner")]["granted"] is True
    assert s.repo.execution_status(policy["task_id"]) == "completed"
    assert len(s.gateway.calls) == 1


@pytest.mark.parametrize(
    "configuration",
    [
        {"bot_knowledge_lifecycle": {"capture_enabled": "true"}},
        {"bot_knowledge_lifecycle": {"unknown": False}},
    ],
)
def test_invalid_automation_configuration_fails_graph_startup(
    monkeypatch, configuration
):
    monkeypatch.setitem(vars(sofa_config), "user_config", configuration)
    with pytest.raises(ValueError, match="bot_knowledge_lifecycle"):
        build_injector(profile=DeployProfile.TEST)


def test_manual_route_uses_original_provider_without_local_reservation(integrated):
    w = integrated
    s = w.s
    from tests.community.knowledge_management.test_auto_authorization import create

    create(s)
    w.catalog.grant_states.side_effect = s.gateway.grant_states
    w.catalog.set_grant.side_effect = s.gateway.set_grant
    with TestClient(w.app) as client:
        url = "/api/knowledge/spaces/1/knowledge-bases/kb-a/bot-authorizations/bot"
        for granted, revision in [(True, 0), (False, 1), (False, 2)]:
            response = client.put(
                url,
                json={
                    "target_owner_id": "owner",
                    "granted": granted,
                    "expected_revision": revision,
                },
            )
            assert response.status_code == 200, response.text
    from agentclaw.community.plugin_api.models import CommonConfig

    with s.db.orm_session() as session:
        assert session.query(CommonConfig).count() == 0
