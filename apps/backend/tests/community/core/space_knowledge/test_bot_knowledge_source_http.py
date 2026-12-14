"""Original synchronous source routes preserve transactional task capture."""

import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import InstanceProvider, Module
from sqlalchemy import event

from agentclaw.community.adapters.http.bot_management import router as routes
from agentclaw.community.adapters.http.dependencies import (
    RequestContext,
    get_request_context,
)
from agentclaw.community.api.bot_manager_sync import BotManagerSyncProtocol
from agentclaw.community.core.bot_management.bot_quota_service_protocol import (
    BotQuotaServiceProtocol,
)
from agentclaw.community.core.bot_management.bot_space import BotSpaceAccessProtocol
from agentclaw.community.core.config.sofa import sofa_config
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.bot.knowledge_effects import (
    NoBotKnowledgePersistenceEffects,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository as BotRepositoryProtocol,
)
from agentclaw.community.core.spaces.models import SpaceType
from agentclaw.community.di import DeployProfile, build_injector
from agentclaw.community.di.config import TaskQueueConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)
from tests.community.core.space_knowledge.test_bot_knowledge_lifecycle import (
    APP,
    changes,
    create,
    store as store,
)


@pytest.fixture
def source_app(store, monkeypatch):
    database, _ = store
    from agentclaw.community.plugin_api.models import CommonConfig
    CommonConfig.__table__.create(database._engine, checkfirst=True)
    monkeypatch.setitem(
        vars(sofa_config),
        "user_config",
        {
            "bot_knowledge_lifecycle": {"capture_enabled": True},
        },
    )
    space_access = Mock()
    space_access.require_space_member.return_value = (
        SimpleNamespace(id=2, space_type=SpaceType.TEAM),
        None,
    )
    quota = Mock()
    quota.guard_add.side_effect = lambda **kwargs: nullcontext()

    class Boundaries(Module):
        def configure(self, binder):
            binder.bind(DatabasePlugin, to=database)
            binder.bind(BotSpaceAccessProtocol, to=InstanceProvider(space_access))
            binder.bind(BotQuotaServiceProtocol, to=quota)
            binder.bind(BotManagerSyncProtocol, to=Mock())
            binder.bind(TaskQueueConfig, to=TaskQueueConfig(app=APP))

    graph = build_injector(profile=DeployProfile.TEST, extra_modules=[Boundaries()])
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_request_context] = lambda: RequestContext(
        user_id="admin", nick_name="Admin"
    )
    monkeypatch.setattr(routes, "super_admin", lambda: ["admin"])
    attach_injector(app, graph)
    return app, graph, database


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 15, 100])
async def test_source_batch_capture_preserves_sync_call_and_noop_on_repeat(
    source_app, size
):
    app, graph, database = source_app
    loop_thread = threading.get_ident()
    writes = []
    body = {
        "space_id": 2,
        "bot_list": [
            {"owner_id": "0001", "bot_id": f"bot-{number}"} for number in range(size)
        ],
    }
    with avernet_tenant_scope("source-http-tenant"):
        seed = BotRepository(database, NoBotKnowledgePersistenceEffects())
        for number in range(size):
            create(seed, bot_id=f"bot-{number}")

    def observe(connection, cursor, statement, parameters, context, executemany):
        if "ac_task_queue" not in statement.lower():
            return
        verb = statement.lstrip().split()[0].upper()
        writes.append((verb, threading.get_ident(), get_current_avernet_tenant()))

    event.listen(database._engine, "before_cursor_execute", observe)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            with avernet_tenant_scope("source-http-tenant"):
                result = (
                    await client.post("/api/bots/change-space-for-others", json=body)
                ).json()
                assert result["data"]["succeeded"] == size
                assert sum(verb == "INSERT" for verb, _, _ in writes) == size
                assert sum(verb == "UPDATE" for verb, _, _ in writes) == 0
                assert all(verb != "SELECT" for verb, _, _ in writes)
                assert all(thread == loop_thread for _, thread, _ in writes)
                assert all(tenant == "source-http-tenant" for _, _, tenant in writes)
                assert len(changes(database)) == size
                writes.clear()
                assert (
                    await client.post("/api/bots/change-space-for-others", json=body)
                ).json()["data"]["succeeded"] == size
                assert writes == []
    finally:
        event.remove(database._engine, "before_cursor_execute", observe)


@pytest.mark.asyncio
async def test_source_http_capture_failure_rolls_back_and_preserves_item_error(
    source_app,
):
    app, graph, database = source_app
    create(BotRepository(database, NoBotKnowledgePersistenceEffects()))
    loop_thread = threading.get_ident()
    threads = []

    def fail(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO ac_task_queue"):
            threads.append(threading.get_ident())
            raise RuntimeError("injected queue failure")

    event.listen(database._engine, "before_cursor_execute", fail)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            result = (
                await client.post(
                    "/api/bots/change-space-for-others",
                    json={
                        "space_id": 2,
                        "bot_list": [{"owner_id": "0001", "bot_id": "0007"}],
                    },
                )
            ).json()
        assert result["data"]["succeeded"] == 0
        assert result["data"]["failed"] == 1
        assert threads and all(thread == loop_thread for thread in threads)
        assert (
            graph.get(BotRepositoryProtocol).get_by_id_and_owner("0007", "0001")[
                "space_id"
            ]
            == 1
        )
        assert changes(database) == []
    finally:
        event.remove(database._engine, "before_cursor_execute", fail)


@pytest.mark.parametrize(
    "module,entry,operation",
    [
        ("bot_management.router", "change_space_for_others", "space_service.change_space"),
        ("bot_management.router", "create_bot_for_others", "create_service.execute"),
        ("bot_management.router", "create_bot", "create_bot_with_authorization"),
        ("bot_management.router", "get_auth_status", "complete_bot_authorization"),
        ("bot_management.router", "delete_bot", "bot_service.delete_bot"),
        ("openapi_v1.bots.router", "create_bot", "create_bot_with_authorization"),
        ("openapi_v1.bots.router", "poll_bot_auth_status", "_complete_auth_status"),
        ("openapi_v1.bots.router", "change_bot_space", "service.change_space"),
        ("openapi_v1.bots.router", "delete_bot", "bot_service.delete_bot"),
        ("openapi_v1.local.router", "create_local_bot", "service.start_create"),
        (
            "openapi_v1.local.router",
            "local_bot_auth_status",
            "service.poll_auth_status",
        ),
        ("openapi_v1.local.router", "delete_local_bot", "service.delete"),
        (
            "service_bot.router_publish",
            "delete_service_bot",
            "publish_service.delete_service_bot",
        ),
        (
            "openapi_v1.service_publications.router",
            "delete_initial_draft",
            "facade.delete_initial_draft",
        ),
    ],
)
def test_source_entry_retains_original_direct_business_call(module, entry, operation):
    """Keep threadpool refactoring outside this feature; batch tests verify capture."""
    import ast
    import importlib
    from pathlib import Path

    target = importlib.import_module(f"agentclaw.community.adapters.http.{module}")
    tree = ast.parse(Path(target.__file__).read_text())
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == entry
    )
    calls = [node for node in ast.walk(method) if isinstance(node, ast.Call)]
    assert any(ast.unparse(call.func) == operation for call in calls)
    assert not any(ast.unparse(call.func) == "run_in_threadpool" for call in calls)
