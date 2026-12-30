"""Phase-one CLI behavior through OpenAPI, SQLite, Passport and the acli port."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.openapi_v1.caller_identity.router import (
    router as caller_router,
)
from agentclaw.community.api.caller_identity_service import (
    CallerIdentityServiceProtocol,
)
from agentclaw.community.api.collaborator_lock_service import (
    CollaboratorLockServiceProtocol,
)
from agentclaw.community.core.caller_identity.contracts import (
    CallerCliNotFoundError,
    CallerCliSyncError,
    McpCallType,
)
from agentclaw.community.core.caller_identity.service import CallerIdentityService
from agentclaw.community.core.skill_center.services.skill_set_clis import (
    BotCliCollector,
)
from agentclaw.community.adapters.http.openapi_v1.bots.acli_clis import (
    operations_router,
    router,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.skill_sets.router import (
    router as sets_router,
)
from agentclaw.community.api.acli_cli_service import AcliCliServiceProtocol
from agentclaw.community.api.skill_set_management_service import (
    SkillSetManagementServiceProtocol,
)
from agentclaw.community.core.acli_clis import managed_delivery, service, tasks
from agentclaw.community.core.acli_clis.port import AcliPortError
from agentclaw.community.core.acli_clis.repository.delivery import CliDeliveryRepository
from agentclaw.community.core.acli_clis.repository.store import SqlAcliOperationStore
from agentclaw.community.core.devices.services.cli_bootstrap import (
    reconcile_cli_bootstrap_scope,
)
from agentclaw.community.log import get_logger
from agentclaw.community.core.mcp.services.cli_capabilities import (
    CliCapabilityManifestResolver,
)
from agentclaw.community.core.mcp.services.cli_passport_scope import (
    CliPassportScopeReconciler,
)
from agentclaw.community.core.mcp.services._defaults import (
    clear_registered_default_capabilities,
    register_default_cli_items,
)
from agentclaw.community.core.models.skill import SkillSet
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.identity.caller_identity import (
    CallerIdentityRepository,
)
from agentclaw.community.core.repository.implementations.platform.task_queue import (
    TaskQueueRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.cli_delivery_model import (
    BotCliDelivery,
)
from agentclaw.community.core.skill_center.authorization_hook import (
    CollaboratorBotCapabilityAuthorizationHook,
)
from agentclaw.community.core.skill_center.cli_models import SkillSetCli
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    RuntimeProjectionResult,
)
from agentclaw.community.core.skill_center.services.skill_set_management_service import (
    SkillSetManagementService,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.task_queue_service import (
    TaskQueueService,
)
from agentclaw.community.core.task_queue.services.wakeup import WorkerWakeup
from agentclaw.community.core.task_queue.services.worker import TaskWorker
from agentclaw.community.di.config import TaskQueueConfig, TaskQueueWorkerConfig
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.plugins.local.tracer import NoopTracer
from tests.community.adapters.http.openapi_v1.conftest import (
    SeamAudit,
    bind_bot_access_seam,
    mount_public_error_handlers,
    user_scoped_client,
)
from tests.community.core.acli_clis.fakes import Collaborators, Engine, Locks, Market
from tests.community.repository.skill_center.capability_desired_state_support import (
    _Database,
)

BOT = "/openapi/v1/bots/bot"
CLIS = f"{BOT}/clis"
SETS = f"{BOT}/skill-sets"
_TEST_AICODING_CLI_ITEMS = (
    {"cli_code": "adev-cli", "cli_name": "adev-cli", "cli_desc": "Test Adev CLI"},
)


class _Passport:
    def __init__(self):
        self.items = []
        self.writes = []
        self.drop = False

    def query_agent_passport(self, bot_id, user_id, *, entity_id=None):
        if bot_id == "source":
            assert (user_id, entity_id) == ("source-owner", "owner")
        return {
            "clis": self.items,
            "mcps": [{"mcp_code": "other-mcp", "identity_mode": "caller"}],
        }

    def update_cli_identity_to_agent_principal(self, *, bot_id, user_id, cli_items):
        self.writes.append([item["cli_code"] for item in cli_items])
        if not self.drop:
            self.items = cli_items

    def has(self, code):
        return any(item["cli_code"] == code for item in self.items)


class _RuntimeProjection:
    failing = False

    async def snapshot_skill_mappings(self, **kwargs):
        return ()

    def resolve_plan(self, **kwargs):
        return SimpleNamespace(projection=SimpleNamespace(skill_mappings=()))

    async def apply_plan(self, **kwargs):
        if self.failing:
            raise RuntimeError("Skill projection unavailable")
        return RuntimeProjectionResult.converged()


class _GrantCheckingEngine(Engine):
    def __init__(self, passport):
        super().__init__({"legacy-cli"})
        self.passport = passport

    async def submit(self, runtime, *, action, name):
        if action == "install":
            assert self.passport.has(name)
        return await super().submit(runtime, action=action, name=name)


class _World:
    def __init__(
        self,
        path,
        *,
        engine="openclaw",
        template=None,
        bot_type="personal",
        identity_bot_id=None,
    ):
        db = _Database(f"sqlite:///{path}")
        self.passport = _Passport()
        self.engine = _GrantCheckingEngine(self.passport)
        self.projection = _RuntimeProjection()
        with db.transactional_orm_session() as session:
            bot = (
                session.query(BotModel).filter_by(bot_id="bot", entity_id="owner").one()
            )
            bot.active_engine = engine
            bot.template_type = template
            bot.bot_type = bot_type
            bot.identity_bot_id = identity_bot_id
            if identity_bot_id is not None:
                session.add(
                    BotModel(
                        bot_id=identity_bot_id,
                        entity_id=bot.entity_id,
                        entity_type=bot.entity_type,
                        owner_id="source-owner",
                        creator_id="source-owner",
                        env="dev",
                    )
                )
            bot.status = "ACTIVE"
            bot.ext = '{"start_status": "SUCCEEDED"}'
            default = SkillSet(
                name="Default",
                env="dev",
                engine_type=engine,
                is_default=True,
                bolt_id="",
                user_id="",
            )
            session.add(default)
            session.flush()
            self.default_id = str(default.id)

        bots = BotRepository(db)
        self.bot = bots.get_by_id_and_entity("bot", "owner")
        capability = CapabilityDesiredStateRepository(db)
        collabs = Collaborators()
        identities = CallerIdentityRepository(db)
        manifest = CliCapabilityManifestResolver()
        reconciler = CliPassportScopeReconciler(
            passport_plugin=self.passport,
            bot_repository=bots,
            identity_repository=identities,
            manifest_resolver=manifest,
        )
        self.db = db
        self.bots = bots
        self.identities = identities
        self.bcs = Mock()
        self.mcp_provider = Mock()
        self.mcp_provider.collect_bot_active_mcps.return_value = []
        self.mcp_sync = AsyncMock()
        self.mcp_sync.sync_mcp_identity_to_agent_principal.return_value = {
            "success": True
        }
        caller = CallerIdentityService(
            bot_repository=bots,
            collaborator_repository=collabs,
            lock_repository=Locks(),
            mcp_provider=self.mcp_provider,
            repository=identities,
            mcp_sync_service=self.mcp_sync,
            cli_scope_reconciler=reconciler,
            cli_collector=BotCliCollector(capability),
            session_validator=Mock(),
            bcs_caller_sync=self.bcs,
        )
        self.reconciler = reconciler
        queue_repo = TaskQueueRepository(db)
        registry = HandlerRegistry()
        wake = WorkerWakeup()
        config = TaskQueueConfig()
        tracer = NoopTracer()
        queue = TaskQueueService(queue_repo, registry, wake, config, tracer)
        store = SqlAcliOperationStore(db)
        delivery_repo = CliDeliveryRepository(db)
        delivery = managed_delivery.ManagedCliDelivery(
            repository=delivery_repo,
            tasks=queue,
            reconciler=reconciler,
            bots=bots,
            recompute_caller=caller.recompute_after_cli_change,
            port=self.engine,
        )
        for handler in (
            delivery,
            tasks.AcliOperationTaskHandler(
                store=store,
                port=self.engine,
                bots=bots,
                reconciler=reconciler,
                delivery=delivery_repo,
            ),
            tasks.AcliCancelTaskHandler(
                store=store,
                port=self.engine,
                tasks=queue_repo,
                delivery=delivery_repo,
                bots=bots,
            ),
        ):
            registry.register(handler, wake_on_enqueue=True)
        self.runner = asyncio.Runner()
        self.worker = TaskWorker(
            queue_repo,
            registry,
            TaskQueueWorkerConfig(batch_size=10, max_concurrency=10),
            wake,
            config,
            tracer,
        )
        direct = service.AcliCliService(
            bot_repository=bots,
            lock_repository=Locks(),
            identity_repository=identities,
            scope_reconciler=reconciler,
            manifest_resolver=manifest,
            port=self.engine,
            market=Market(),
            collaborators=collabs,
            task_queue=queue,
            task_repository=queue_repo,
            store=store,
            managed_delivery=delivery,
            capabilities=capability,
        )
        skill_sets = SkillSetManagementService(
            capability,
            bots,
            self.projection,
            None,
            self.passport,
            CollaboratorBotCapabilityAuthorizationHook(collabs),
            SeamAudit(),
            None,
            None,
            None,
            ext_info_provider=lambda _: None,
            recovery=SimpleNamespace(ensure=lambda **kwargs: None),
            cli_delivery=delivery,
        )

        self.skill_sets = skill_sets

        def bindings(binder):
            bind_bot_access_seam(binder, bots=bots, collaborators=collabs)
            binder.bind(CallerIdentityServiceProtocol, to=caller)
            binder.bind(
                CollaboratorLockServiceProtocol,
                to=Mock(
                    **{
                        "get_lock_info.return_value": SimpleNamespace(
                            lock=None, has_collaborators=False
                        )
                    }
                ),
            )
            binder.bind(AcliCliServiceProtocol, to=direct)
            binder.bind(SkillSetManagementServiceProtocol, to=skill_sets)

        app = mount_public_error_handlers(FastAPI())
        for route_group in (router, operations_router, sets_router, caller_router):
            app.include_router(route_group)
        app.dependency_overrides[require_principal] = lambda: {"user_id": "owner"}
        injector = Injector([bindings])
        attach_injector(app, injector)
        app.state.injector = injector
        self.client = user_scoped_client(app, "owner")

    def drain(self, rounds=30):
        async def drain():
            for _ in range(rounds):
                if not await self.worker.run_once():
                    break

        self.runner.run(drain())

    def create_set(self, name):
        set_id = _data(self.client.post(SETS, json={"name": name}), 201)["id"]
        _data(self.client.post(f"{SETS}/{set_id}/deactivate"))
        return set_id

    def listed(self):
        return {item["cli_code"]: item for item in _data(self.client.get(CLIS))}

    def aggregate(self):
        return self.bots.get_by_id_and_entity("bot", "owner")["call_type"]

    def patch_cli(self, code, call_type):
        return self.client.patch(
            f"{CLIS}/{code}/call-type", json={"call_type": call_type}
        )

    def patch_mcp(self, call_type):
        return self.client.patch(
            f"{BOT}/mcps/example-mcp/call-type", json={"call_type": call_type}
        )

    def submitted(self):
        return [call[2:] for call in self.engine.calls if call[0] == "submit"]

    def bootstrap_codes(self):
        result = reconcile_cli_bootstrap_scope(
            self.reconciler,
            bot=self.bot,
            device_id="device",
            bot_id="bot",
            logger=get_logger(),
        )
        return result["cli_codes"]


def _data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(managed_delivery, "POLL_SECONDS", 0)
    monkeypatch.setattr(tasks, "POLL_SECONDS", 0)
    monkeypatch.setattr(service, "SYNC_WAIT_SECONDS", 0.02)
    monkeypatch.setattr(service, "WAIT_POLL_SECONDS", 0.005)
    clear_registered_default_capabilities()
    register_default_cli_items("aicoding", _TEST_AICODING_CLI_ITEMS)

    worlds = []

    def build(**kwargs):
        app = _World(tmp_path / "cli.sqlite", **kwargs)
        worlds.append(app)
        return app

    try:
        yield build
    finally:
        for app in worlds:
            app.runner.close()
        clear_registered_default_capabilities()


def test_inactive_set_keeps_the_claim_until_membership_or_set_is_removed(world):
    app = world()
    first, second = (app.create_set(name) for name in ("First", "Second"))
    member = f"{SETS}/{first}/clis/example-cli"
    assert _data(app.client.put(member))["changed"] is True
    assert _data(app.client.put(member))["changed"] is False
    conflict = app.client.put(f"{SETS}/{second}/clis/example-cli")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == 409203
    owner = {
        "owning_skill_set_id": first,
        "skill_set_name": "First",
        "skill_set_is_active": False,
    }
    context = conflict.json()["data"]["conflict_context"]
    assert context["resource_type"] == "cli"
    assert context["resource_code"] == "example-cli"
    assert context["conflicting_skill_sets"] == [{"id": int(first), "name": "First"}]
    assert conflict.json()["data"] == {**owner, "conflict_context": context}
    assert (
        app.client.post(CLIS, json={"cli_code": "example-cli"}).json()["code"] == 409202
    )
    _data(app.client.post(f"{SETS}/{first}/activate"))
    app.drain()
    assert app.listed()["example-cli"]["delivery_status"] == "succeeded"
    conflict = app.client.put(f"{SETS}/{second}/clis/example-cli")
    assert conflict.status_code == 409
    assert conflict.json()["data"] == {
        **owner,
        "skill_set_is_active": True,
        "conflict_context": context,
    }
    _data(app.client.post(f"{SETS}/{first}/deactivate"))
    app.drain()
    conflict = app.client.put(f"{SETS}/{second}/clis/example-cli")
    assert conflict.status_code == 409
    context = conflict.json()["data"]["conflict_context"]
    assert context["resource_type"] == "cli"
    assert context["resource_code"] == "example-cli"
    assert context["conflicting_skill_sets"] == [{"id": int(first), "name": "First"}]
    assert conflict.json()["data"] == {**owner, "conflict_context": context}
    assert app.client.delete(f"{SETS}/{first}").status_code == 200
    assert _data(app.client.put(f"{SETS}/{second}/clis/example-cli"))["changed"] is True
    assert app.listed()["legacy-cli"]["legacy_runtime"] is True
    assert app.submitted() == [("install", "example-cli"), ("uninstall", "example-cli")]


def test_unsupported_engine_rejects_cli_membership_writes(world):
    app = world(engine="aicoding")
    set_id = app.create_set("Project")
    _data(app.client.post(f"{SETS}/{set_id}/activate"))
    member = f"{SETS}/{set_id}/clis/example-cli"
    unsupported = app.client.get(CLIS)
    assert unsupported.status_code == 501

    for write in (app.client.put, app.client.delete):
        response = write(member)
        assert response.status_code == 501, response.text
        assert response.json()["code"] == unsupported.json()["code"]

    assert _data(app.client.get(f"{SETS}/{set_id}/clis")) == []
    app.drain()
    assert app.passport.writes == []
    assert app.submitted() == []


@pytest.mark.parametrize("default_code", ["dataphin", "adev-cli"])
def test_default_exclusion_only_removes_the_default_source(world, default_code):
    app = world(engine="claude_code", template="applicationCoding")
    ordinary = app.create_set("Project")
    default_set = f"{SETS}/{app.default_id}/clis"
    default_member = f"{default_set}/{default_code}"
    before = {item["cli_code"] for item in _data(app.client.get(default_set))}
    assert default_code in before
    assert app.client.put(f"{SETS}/{ordinary}/clis/{default_code}").status_code == 409
    assert _data(app.client.delete(default_member))["changed"] is True
    assert default_code not in {
        item["cli_code"] for item in _data(app.client.get(default_set))
    }
    assert default_code not in app.bootstrap_codes()
    assert not app.passport.has(default_code)
    assert (
        app.client.post(CLIS, json={"cli_code": default_code}).json()["code"] == 409210
    )
    _data(app.client.put(f"{SETS}/{ordinary}/clis/{default_code}"))
    _data(app.client.post(f"{SETS}/{ordinary}/activate"))
    app.drain()
    assert app.listed()[default_code]["desired"] is True
    assert app.listed()[default_code]["default"] is False
    conflict = app.client.put(default_member).json()
    assert conflict["code"] == 409203
    context = conflict["data"]["conflict_context"]
    assert context["resource_type"] == "cli"
    assert context["resource_code"] == default_code
    assert context["conflicting_skill_sets"] == [
        {"id": int(ordinary), "name": "Project"}
    ]
    assert _data(app.client.delete(default_member))["changed"] is False
    app.drain()
    assert app.listed()[default_code]["installed"] is True
    assert default_code not in app.bootstrap_codes()
    assert app.passport.has(default_code)


def test_cli_delivery_survives_unrelated_skill_projection_failure(world):
    app = world()
    set_id = app.create_set("Project")
    _data(app.client.put(f"{SETS}/{set_id}/clis/example-cli"))
    app.projection.failing = True
    result = _data(app.client.post(f"{SETS}/{set_id}/activate"))
    assert result["runtime_projection"]["status"] == "PENDING"
    app.drain()
    assert app.listed()["example-cli"]["installed"] is True
    assert app.listed()["example-cli"]["delivery_status"] == "succeeded"


@pytest.mark.parametrize("initial_status", ["pending", "running", "failed"])
@pytest.mark.parametrize("reactivate_before_drain", [False, True])
def test_pending_deactivation_supersedes_old_cli_install(
    world, initial_status, reactivate_before_drain
):
    app = world()
    set_path = f"{SETS}/{app.create_set('Project')}"
    _data(app.client.put(f"{set_path}/clis/example-cli"))
    _data(app.client.post(f"{set_path}/activate"))
    if initial_status == "failed":
        app.engine.errors["submit"] = [AcliPortError("install_failed", "bad package")]
        app.drain()
    elif initial_status == "running":
        app.drain(rounds=1)
    old = app.listed()["example-cli"]
    assert old["delivery_status"] == initial_status

    app.projection.failing = True
    result = _data(app.client.post(f"{set_path}/deactivate"))
    assert result["runtime_projection"]["status"] == "PENDING"
    assert app.listed()["example-cli"]["desired"] is False
    if reactivate_before_drain:
        result = _data(app.client.post(f"{set_path}/activate"))
        assert result["runtime_projection"]["status"] == "PENDING"
        assert app.listed()["example-cli"]["desired"] is True
    retry = app.client.post(f"{CLIS}/example-cli/retry")
    assert retry.status_code == 409
    assert retry.json()["code"] == 409212
    app.drain()
    assert (
        app.listed().get("example-cli", {}).get("installed", False)
        is reactivate_before_drain
    )
    earlier = [("install", "example-cli")] if initial_status == "failed" else []
    if reactivate_before_drain:
        earlier.append(("install", "example-cli"))
    assert app.submitted() == earlier
    if initial_status != "failed":
        assert (
            _data(app.client.get(f"{BOT}/cli-operations/{old['last_operation_id']}"))[
                "status"
            ]
            == "cancelled"
        )

    app.projection.failing = False
    _data(app.client.post(f"{set_path}/activate"))
    app.drain()
    assert app.listed()["example-cli"]["installed"] is True


def test_pending_activation_supersedes_old_cli_uninstall(world):
    app = world()
    set_path = f"{SETS}/{app.create_set('Project')}"
    _data(app.client.put(f"{set_path}/clis/example-cli"))
    _data(app.client.post(f"{set_path}/activate"))
    app.drain()
    _data(app.client.post(f"{set_path}/deactivate"))

    app.projection.failing = True
    result = _data(app.client.post(f"{set_path}/activate"))
    assert result["runtime_projection"]["status"] == "PENDING"
    assert app.listed()["example-cli"]["desired"] is True
    app.drain()
    assert app.listed()["example-cli"]["installed"] is True
    assert app.submitted() == [("install", "example-cli"), ("install", "example-cli")]


def test_offline_cli_mutations_leave_membership_and_delivery_unchanged(world):
    app = world()
    set_path = f"{SETS}/{app.create_set('Project')}"
    _data(app.client.put(f"{set_path}/clis/example-cli"))
    _data(app.client.post(f"{set_path}/activate"))
    app.drain()
    before = app.listed()["example-cli"]

    for method, path, kwargs in (
        ("post", CLIS, {"json": {"cli_code": "direct-cli"}}),
        ("delete", f"{CLIS}/legacy-cli?async=true", {}),
        ("put", f"{set_path}/clis/another-cli", {}),
        ("delete", f"{set_path}/clis/example-cli", {}),
        ("post", f"{set_path}/deactivate", {}),
    ):
        app.engine.errors["list"] = [AcliPortError("not_running", "offline")]
        response = getattr(app.client, method)(path, **kwargs)
        assert response.status_code == 409, response.text

    assert [item["cli_code"] for item in _data(app.client.get(f"{set_path}/clis"))] == [
        "example-cli"
    ]
    assert app.listed()["example-cli"] == before
    assert "direct-cli" not in app.listed()
    assert not app.passport.has("direct-cli")


def test_batch_grants_once_and_serial_delivery_isolates_failure_and_retry(world):
    app = world()
    set_id = app.create_set("Project")
    for code in ("bad-cli", "good-cli"):
        _data(app.client.put(f"{SETS}/{set_id}/clis/{code}"))
    app.engine.errors["submit"] = [AcliPortError("install_failed", "bad package")]
    _data(app.client.post(f"{SETS}/{set_id}/activate"))
    assert app.passport.writes == [["bad-cli", "good-cli"]]
    app.drain()
    listed = app.listed()
    assert listed["bad-cli"]["delivery_status"] == "failed"
    assert listed["bad-cli"]["desired"] is True
    assert "bad package" in listed["bad-cli"]["last_error"]
    assert listed["good-cli"]["delivery_status"] == "succeeded"
    operation = _data(app.client.post(f"{CLIS}/bad-cli/retry"), 202)
    assert operation["operation_id"] != listed["bad-cli"]["last_operation_id"]
    app.drain()
    assert app.listed()["bad-cli"]["installed"] is True


def test_new_delivery_keeps_the_drain_alive_during_completion(world, monkeypatch):
    app = world()
    _data(app.client.post(f"{CLIS}?async=true", json={"cli_code": "first-cli"}), 202)
    complete = TaskQueueRepository.complete_if_current
    completion_results = []

    def signal_before_completion(repository, **kwargs):
        if not completion_results:
            # The worker has observed an empty drain, but still holds its claim.
            _data(
                app.client.post(f"{CLIS}?async=true", json={"cli_code": "second-cli"}),
                202,
            )
        completed = complete(repository, **kwargs)
        completion_results.append(completed)
        return completed

    monkeypatch.setattr(
        TaskQueueRepository, "complete_if_current", signal_before_completion
    )
    app.drain()

    assert completion_results == [False, True]
    assert app.submitted() == [("install", "first-cli"), ("install", "second-cli")]
    assert app.listed()["second-cli"]["delivery_status"] == "succeeded"


def test_direct_queued_operation_can_be_polled_and_cancel_keeps_desired_state(world):
    app = world(bot_type="service")
    app.engine.autorun = None
    first = _data(
        app.client.post(f"{CLIS}?stage=draft", json={"cli_code": "first-cli"}), 202
    )
    app.drain(rounds=2)
    second = _data(app.client.post(CLIS, json={"cli_code": "second-cli"}), 202)
    assert (
        _data(app.client.get(f"{BOT}/cli-operations/{second['operation_id']}"))[
            "status"
        ]
        == "running"
    )
    set_id = app.create_set("Project")
    assert app.client.put(f"{SETS}/{set_id}/clis/second-cli").json()["code"] == 409201

    cancel = _data(app.client.post(f"{CLIS}/first-cli/install/cancel?async=true"), 202)
    app.drain(rounds=4)
    op_id = app.engine.active["draft"]
    assert app.engine.ops[op_id].state == "cancelling"
    app.engine.finish(op_id, "cancelled")
    app.engine.autorun = "succeeded"
    app.drain()
    assert (
        _data(app.client.get(f"{BOT}/cli-operations/{cancel['operation_id']}"))[
            "status"
        ]
        == "succeeded"
    )
    assert (
        _data(app.client.get(f"{BOT}/cli-operations/{first['operation_id']}"))["status"]
        == "cancelled"
    )
    listed = app.listed()
    assert listed["first-cli"]["desired"] is True
    assert listed["first-cli"]["delivery_status"] == "cancelled"
    assert listed["second-cli"]["delivery_status"] == "succeeded"

    assert listed["legacy-cli"]["legacy_runtime"] is True
    assert ("uninstall", "legacy-cli") not in app.submitted()
    _data(app.client.delete(f"{CLIS}/legacy-cli?async=true"), 202)
    app.drain()
    assert "legacy-cli" not in app.listed()


def test_passport_readback_is_required_even_if_the_write_returns_success(world):
    app = world()
    app.passport.drop = True
    _data(app.client.post(CLIS, json={"cli_code": "ungranted-cli"}), 202)
    app.drain()
    assert app.listed()["ungranted-cli"]["delivery_status"] == "failed"
    assert app.listed()["ungranted-cli"]["desired"] is True
    assert not app.submitted()


def test_one_of_two_concurrent_sets_can_claim_the_same_package(world):
    app = world()
    first, second = (app.create_set(name) for name in ("First", "Second"))

    def claim(set_id):
        return app.client.put(f"{SETS}/{set_id}/clis/contested-cli").status_code

    with ThreadPoolExecutor(max_workers=2) as clients:
        assert sorted(clients.map(claim, (first, second))) == [200, 409]


def test_cancel_uninstall_preserves_inactive_membership_and_absent_desired_state(world):
    app = world()
    set_id = app.create_set("Project")
    path = f"{SETS}/{set_id}"
    _data(app.client.put(f"{path}/clis/keep-member-cli"))
    _data(app.client.post(f"{path}/activate"))
    app.drain()
    assert app.listed()["keep-member-cli"]["installed"]

    app.engine.autorun = None
    _data(app.client.post(f"{path}/deactivate"))
    app.drain(rounds=3)
    _data(app.client.post(f"{CLIS}/keep-member-cli/uninstall/cancel?async=true"), 202)
    app.drain(rounds=3)
    op_id = app.engine.active["draft"]
    assert app.engine.ops[op_id].state == "cancelling"
    app.engine.finish(op_id, "cancelled")
    app.drain()

    item = app.listed()["keep-member-cli"]
    assert (item["desired"], item["installed"], item["delivery_status"]) == (
        False,
        True,
        "cancelled",
    )
    assert [member["cli_code"] for member in _data(app.client.get(f"{path}/clis"))] == [
        "keep-member-cli"
    ]
    app.engine.autorun = "succeeded"
    _data(app.client.post(f"{CLIS}/keep-member-cli/retry"), 202)
    app.drain()
    assert "keep-member-cli" not in app.listed()
    assert app.passport.has("keep-member-cli")


def test_verify_and_online_keep_the_low_level_stage_operation(world):
    app = world(bot_type="service")
    for stage in ("verify", "online"):
        response = app.client.post(
            f"{CLIS}?stage={stage}&async=true", json={"cli_code": "stage-cli"}
        )
        _data(response, 202)
        assert (
            app.client.post(
                f"{CLIS}?stage={stage}&async=true",
                json={"cli_code": "other-cli"},
            ).status_code
            == 409
        )
        app.drain()
        assert "stage-cli" in app.engine.installed[stage]
    assert "stage-cli" not in app.listed()


def test_explicit_uninstall_cannot_remove_a_different_package_by_command_alias(world):
    app = world()
    # The in-memory port reports "le" as the command for "legacy-cli".
    _data(app.client.delete(f"{CLIS}/le?async=true"), 202)
    app.drain()
    assert app.listed()["legacy-cli"]["legacy_runtime"]
    assert ("submit", "draft", "uninstall", "le") not in app.engine.calls


def test_retry_uninstall_completes_without_resubmitting_after_local_removal(world):
    app = world()
    app.engine.autorun = None
    _data(app.client.delete(f"{CLIS}/legacy-cli?async=true"), 202)
    app.drain(rounds=3)
    first = app.engine.active["draft"]
    app.engine.installed["draft"].remove("legacy-cli")
    app.engine.finish(first, "failed")
    app.drain()

    app.engine.autorun = "succeeded"
    retry = _data(app.client.post(f"{CLIS}/legacy-cli/retry"), 202)
    app.drain()
    assert app.engine.calls.count(("submit", "draft", "uninstall", "legacy-cli")) == 1
    assert (
        _data(app.client.get(f"{BOT}/cli-operations/{retry['operation_id']}"))["status"]
        == "succeeded"
    )


def test_manifest_default_and_market_cli_deltas_go_through_the_managed_worker(
    world, monkeypatch
):
    from datetime import datetime

    import yaml

    from agentclaw.community.core.apply_engine.capabilities import (
        Category,
        resolve_capabilities,
    )
    from agentclaw.community.core.apply_engine.context import ApplyContext
    from agentclaw.community.core.apply_engine.delivery import ArcaDelivery
    from agentclaw.community.core.apply_engine.materialisers.capabilities import (
        CapabilitiesMaterialiser,
    )
    from agentclaw.community.core.apply_engine.orchestrator import ApplyOrchestrator
    from agentclaw.community.core.apply_engine.outcomes import ApplyStatus
    from agentclaw.community.core.apply_engine.skill_set_apply_delegates import (
        PlatformSkillSetApply,
    )
    from agentclaw.community.core.bot_config_manifest.schema.validator import (
        validate_document,
    )
    from agentclaw.community.core.bot_config_manifest.sources.source_resolver import (
        DeclaredSourceResolver,
    )
    from tests.community.core.apply_engine._fakes import (
        EngineRig,
        FakeManifestContent,
        FakeObjectCredentials,
        manifest_compiler,
        real_validator,
        seeded_object_store,
    )

    app = world(engine="claude_code", template="applicationCoding")
    # Isolate the independent default MCP catalogue from this CLI scenario.
    monkeypatch.setattr(
        app.skill_sets, "_platform_default_mcp_codes", lambda *_: frozenset()
    )
    caps = resolve_capabilities(
        active_engine="claude_code", bot_type="personal", is_teclaw=lambda _: False
    )
    ctx = ApplyContext(
        "bot",
        "owner",
        "owner",
        "owner",
        "dev",
        "teamclaw",
        "claude_code",
        "personal",
        app.bot,
        caps,
        "apply-cli",
    )
    content = FakeManifestContent()
    compiler = manifest_compiler(
        content=content,
        resolver=DeclaredSourceResolver(
            content, FakeObjectCredentials(), seeded_object_store()
        ),
    )
    materialiser = CapabilitiesMaterialiser(
        None,
        None,
        real_validator(),
        content,
        None,
        None,
        PlatformSkillSetApply(app.skill_sets),
        None,
        None,
    )
    rig = EngineRig(
        ApplyOrchestrator(
            {Category.CAPABILITIES: materialiser},
            steps=ArcaDelivery(lambda: None).steps_for,
        ),
        compiler,
        only={Category.CAPABILITIES},
    )

    def apply(target, *, preview=False):
        document = yaml.safe_dump(
            {"schema_version": 1, "manifest": {"capabilities": target}}
        )
        report = app.runner.run(
            rig.apply(
                ctx,
                validate_document(document, caps).parsed,
                apply_id=ctx.apply_id,
                trigger="explicit",
                started_at=datetime.now(),
                dry_run=preview,
            )
        )
        assert report.status is ApplyStatus.SUCCEEDED, [
            e.reason for c in report.categories for e in c.entries
        ]
        return report

    def default_codes():
        return {
            item["cli_code"]
            for item in _data(app.client.get(f"{SETS}/{app.default_id}/clis"))
        }

    baseline = default_codes()
    assert {"dataphin", "adev-cli"} <= baseline  # YAML and engine/template defaults
    target = {"clis": [{"cli_code": "example-cli"}]}
    apply(target, preview=True)
    assert default_codes() == baseline
    assert app.submitted() == []

    apply(target)
    assert default_codes() == baseline  # omitted skill_sets preserves Default
    app.drain()
    assert app.listed()["example-cli"]["installed"]
    assert app.listed()["legacy-cli"]["legacy_runtime"]
    previous = list(app.submitted())
    apply(target)
    app.drain()
    assert app.submitted() == previous

    apply({"clis": [{"cli_code": "example-cli"}], "skill_sets": []})
    assert default_codes() == set()  # explicit empty releases Default

    apply({"clis": [], "skill_sets": [{"name": "default"}]})
    assert default_codes() == baseline
    app.drain()
    assert ("uninstall", "example-cli") in app.submitted()
    assert ("uninstall", "legacy-cli") not in app.submitted()

    apply({"clis": [{"cli_code": "dataphin"}], "skill_sets": [{"name": "default"}]})
    assert default_codes() == baseline - {"dataphin"}
    assert app.skill_sets.read_apply_snapshot(
        bot_id="bot", owner_id="owner", actor_id="owner"
    ).direct_cli_codes == {
        "dataphin",
    }


def test_caller_patch_grants_new_desired_cli_before_install_and_is_idempotent(world):
    app = world(bot_type="service")
    app.passport.drop = True
    _data(app.client.post(CLIS, json={"cli_code": "custom-cli"}), 202)
    assert not app.passport.has("custom-cli")
    assert not app.submitted()
    app.passport.drop = False

    path = f"{CLIS}/custom-cli/call-type"
    result = _data(app.client.patch(path, json={"call_type": "caller"}))
    assert result["bot_call_type"] == "caller"
    assert app.passport.items == [
        {
            "cli_code": "custom-cli",
            "cli_name": "custom-cli",
            "cli_desc": "",
            "identity_mode": "caller",
        }
    ]
    count = len(app.passport.writes)
    assert _data(app.client.patch(path, json={"call_type": "caller"})) == result
    assert len(app.passport.writes) == count
    assert app.bcs.sync_caller_config.call_args.kwargs["enabled"] is True


@pytest.mark.parametrize(
    "source",
    [
        "deactivate",
        "deactivate_pending",
        "remove_member",
        "direct",
        "yaml_default",
        "static_default",
    ],
)
def test_owner_can_remove_last_caller_cli_and_reactivate_its_override(
    world, monkeypatch, source
):
    monkeypatch.setattr(
        "agentclaw.community.core.access.admin_scopes.super_admin", lambda: ()
    )
    app = world(
        bot_type="service",
        engine="claude_code"
        if source in {"yaml_default", "static_default"}
        else "openclaw",
        template="applicationCoding"
        if source in {"yaml_default", "static_default"}
        else None,
    )
    code = {"yaml_default": "dataphin", "static_default": "adev-cli"}.get(
        source, "custom-cli"
    )
    if source in {"deactivate", "deactivate_pending", "remove_member"}:
        set_id = app.create_set("Project")
        set_path = f"{SETS}/{set_id}"
        member = f"{set_path}/clis/{code}"
        _data(app.client.put(member))
        _data(app.client.post(f"{set_path}/activate"))
        if source in {"deactivate", "deactivate_pending"}:
            remove = partial(app.client.post, f"{set_path}/deactivate")
            restore = partial(app.client.post, f"{set_path}/activate")
        else:
            remove = partial(app.client.delete, member)
            restore = partial(app.client.put, member)
    elif source == "direct":
        _data(app.client.post(CLIS, json={"cli_code": code}), 202)
        remove = partial(app.client.delete, f"{CLIS}/{code}?async=true")
        restore = partial(app.client.post, CLIS, json={"cli_code": code})
    else:
        member = f"{SETS}/{app.default_id}/clis/{code}"
        remove = partial(app.client.delete, member)
        restore = partial(app.client.put, member)

    _data(app.patch_cli(code, "caller"))
    assert app.patch_cli(code, "owner").status_code == 409

    app.drain()
    app.projection.failing = source == "deactivate_pending"
    _data(remove(), 202 if source == "direct" else 200)
    app.projection.failing = False
    assert app.aggregate() == "owner"
    assert app.identities.list_draft_cli_call_types(
        app.bot["id"], app.bot["active_engine"]
    ) == {
        code: McpCallType.CALLER,
    }
    assert app.passport.has(code)
    assert app.bcs.sync_caller_config.call_args.kwargs["enabled"] is False
    with pytest.raises(CallerCliNotFoundError):
        app.patch_cli(code, "caller")

    app.drain()
    assert app.passport.has(code)
    _data(restore(), 202 if source == "direct" else 200)
    assert app.aggregate() == "caller"


def test_engine_switch_rejects_cli_even_with_old_install_and_grant(world):
    app = world(bot_type="service")
    _data(app.client.post(CLIS, json={"cli_code": "custom-cli"}), 202)
    assert app.passport.has("custom-cli")
    with app.db.transactional_orm_session() as session:
        session.query(BotModel).filter_by(
            id=app.bot["id"]
        ).one().active_engine = "aicoding"

    with pytest.raises(CallerCliNotFoundError):
        app.patch_cli("custom-cli", "caller")


def test_caller_patch_compensates_if_passport_drops_write(world):
    app = world(bot_type="service")
    app.passport.drop = True
    _data(app.client.post(CLIS, json={"cli_code": "custom-cli"}), 202)
    with pytest.raises(CallerCliSyncError):
        app.patch_cli("custom-cli", "caller")

    assert app.aggregate() == "owner"
    assert app.identities.list_draft_cli_call_types(app.bot["id"], "openclaw") == {}
    app.bcs.sync_caller_config.assert_not_called()
    app.passport.drop = False
    assert _data(app.patch_cli("custom-cli", "caller"))["bot_call_type"] == "caller"


def test_mcp_guard_and_compensation_ignore_inactive_cli_override(world, monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.access.admin_scopes.super_admin", lambda: ()
    )
    app = world(bot_type="service")
    _data(app.client.post(CLIS, json={"cli_code": "custom-cli"}), 202)
    _data(app.patch_cli("custom-cli", "caller"))
    _data(app.client.delete(f"{CLIS}/custom-cli?async=true"), 202)
    app.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "example-mcp"}
    ]

    app.mcp_sync.sync_mcp_identity_to_agent_principal.return_value = {"success": False}
    assert app.patch_mcp("caller").status_code == 502
    assert app.aggregate() == "owner"

    app.mcp_sync.sync_mcp_identity_to_agent_principal.return_value = {"success": True}
    _data(app.patch_mcp("caller"))
    assert app.patch_mcp("owner").status_code == 409
    monkeypatch.setattr(
        "agentclaw.community.core.access.admin_scopes.super_admin", lambda: ("owner",)
    )
    assert _data(app.patch_mcp("owner"))["bot_call_type"] == "owner"
    assert app.identities.list_draft_cli_call_types(app.bot["id"], "openclaw") == {
        "custom-cli": McpCallType.CALLER,
    }


def test_caller_patch_rechecks_cli_membership_under_the_bot_lock(world, monkeypatch):
    app = world(bot_type="service")
    _data(app.client.post(CLIS, json={"cli_code": "custom-cli"}), 202)
    collected = Event()
    removed = Event()
    original = BotCliCollector.collect_bot_active_clis

    def observe_collection(self, bot, **kwargs):
        codes = original(self, bot, **kwargs)
        if "custom-cli" in codes and not collected.is_set():
            collected.set()
            assert removed.wait(10)
        return codes

    monkeypatch.setattr(BotCliCollector, "collect_bot_active_clis", observe_collection)
    with ThreadPoolExecutor(max_workers=1) as pool:
        patch = pool.submit(app.patch_cli, "custom-cli", "caller")
        try:
            assert collected.wait(10)
            _data(app.client.delete(f"{CLIS}/custom-cli?async=true"), 202)
        finally:
            removed.set()
        with pytest.raises(CallerCliNotFoundError):
            patch.result(timeout=10)
    assert app.aggregate() == "owner"
    assert app.identities.list_draft_cli_call_types(app.bot["id"], "openclaw") == {}


def test_direct_delete_allows_removing_manifest_direct_default_cli_preserving_exclusion(
    world,
):
    from agentclaw.community.core.skill_center.cli_models import (
        DefaultSkillSetCliExclusion,
    )

    app = world()
    # Seed the ADR 0018 legal Direct state (exclusion + Installation) for a platform default CLI.
    with app.db.transactional_orm_session() as session:
        session.add(
            DefaultSkillSetCliExclusion(
                avernet_tenant="teamclaw",
                user_id="owner",
                bot_id="bot",
                skill_set_id=int(app.default_id),
                cli_code="dataphin",
            )
        )
        session.add(
            BotCliDelivery(
                env="dev",
                bot_pk=app.bot["id"],
                stage="draft",
                cli_code="dataphin",
                desired_action="install",
                status="succeeded",
                last_operation_id="f" * 32,
            )
        )
    _data(app.client.delete(f"{CLIS}/dataphin?async=true"), 202)
    app.drain()
    # Exclusion stays intact; installation is removed, and fresh Direct POST still refuses platform default.
    assert "dataphin" not in {
        item["cli_code"]
        for item in _data(app.client.get(f"{SETS}/{app.default_id}/clis"))
    }
    assert app.client.post(CLIS, json={"cli_code": "dataphin"}).status_code == 409


def test_direct_post_requeues_failed_delivery_and_pending_delivery_can_be_cancelled(
    world,
):
    app = world()
    app.engine.autorun = None
    first = _data(
        app.client.post(f"{CLIS}?async=true", json={"cli_code": "first-cli"}), 202
    )
    second = _data(
        app.client.post(f"{CLIS}?async=true", json={"cli_code": "second-cli"}), 202
    )
    app.drain(rounds=2)
    # second-cli is still pending behind running first-cli; cancelling it succeeds without touching desired state.
    cancel_res = _data(app.client.post(f"{CLIS}/second-cli/install/cancel"), 200)
    assert cancel_res["status"] == "succeeded"
    assert app.listed()["second-cli"]["desired"] is True
    assert app.listed()["second-cli"]["delivery_status"] == "cancelled"
    assert (
        _data(app.client.get(f"{BOT}/cli-operations/{second['operation_id']}"))[
            "status"
        ]
        == "cancelled"
    )

    # Re-posting Direct install on a cancelled/failed CLI re-queues a fresh delivery operation.
    app.engine.autorun = "succeeded"
    app.engine.finish(app.engine.active["draft"], "succeeded")
    app.drain()
    requeued = _data(
        app.client.post(f"{CLIS}?async=true", json={"cli_code": "second-cli"}), 202
    )
    assert requeued["operation_id"] != second["operation_id"]
    app.drain()
    assert app.listed()["second-cli"]["installed"] is True
    assert app.listed()["second-cli"]["delivery_status"] == "succeeded"
    assert app.listed()["first-cli"]["installed"] is True
    assert first["operation_id"] != requeued["operation_id"]


@pytest.mark.parametrize("entry", ["skill_set", "direct"])
def test_inherited_cli_add_checks_source_before_persisting_intent(world, entry):
    app = world(identity_bot_id="source")
    code = "example-cli"
    if entry == "skill_set":
        set_path = f"{SETS}/{app.create_set('Project')}"
        _data(app.client.post(f"{set_path}/activate"))
        submit = partial(app.client.put, f"{set_path}/clis/{code}")
        success_status = 200
    else:
        submit = partial(app.client.post, f"{CLIS}?async=true", json={"cli_code": code})
        success_status = 202

    denied = submit()

    assert denied.status_code == 403, denied.text
    assert code in denied.json()["message"]
    assert "source" in denied.json()["message"]
    with app.db.orm_session() as session:
        assert not session.query(SkillSetCli).filter_by(cli_code=code).count()
        assert not session.query(BotCliDelivery).filter_by(cli_code=code).count()
    assert not app.submitted()

    app.passport.items = [{"cli_code": code, "identity_mode": "owner"}]
    _data(submit(), success_status)
    app.drain()

    assert app.listed()[code]["delivery_status"] == "succeeded"
    assert ("install", code) in app.submitted()
    assert not app.passport.writes


def test_inherited_caller_mode_is_read_only(world):
    app = world(bot_type="service", identity_bot_id="source")
    code = "example-cli"
    app.passport.items = [{"cli_code": code, "identity_mode": "owner"}]
    _data(app.client.post(f"{CLIS}?async=true", json={"cli_code": code}), 202)
    app.drain()
    before = app.aggregate()

    for response in (app.patch_cli(code, "caller"), app.patch_mcp("caller")):
        assert response.status_code == 403, response.text
        assert "source" in response.json()["message"]

    assert app.aggregate() == before
    assert (
        app.identities.list_draft_cli_call_types(
            app.bot["id"], app.bot["active_engine"]
        )
        == {}
    )
    assert not app.passport.writes
    app.mcp_sync.sync_mcp_identity_to_agent_principal.assert_not_awaited()


def test_managed_delivery_default_poll_interval_is_5s(tmp_path):
    """Default managed_delivery poll interval is 5s when waiting on a running operation."""
    assert managed_delivery.POLL_SECONDS == 5.0
    clear_registered_default_capabilities()
    app = _World(tmp_path / "poll5s.sqlite")
    try:
        app.engine.autorun = None
        _data(app.client.post(f"{CLIS}?async=true", json={"cli_code": "slow-cli"}), 202)
        delivery_handler = app.worker._registry.get(managed_delivery.CLI_DELIVERY_TASK_TYPE)
        payload = {
            "bot_pk": int(app.bot["id"]),
            "bot_id": "bot",
            "entity_id": "owner",
            "tenant": "teamclaw",
            "actor_id": "owner",
            "stage": "draft",
        }
        first_outcome = delivery_handler.handle(payload)
        assert getattr(first_outcome, "delay_seconds", None) == 5.0
        second_outcome = delivery_handler.handle(payload)
        assert getattr(second_outcome, "delay_seconds", None) == 5.0
    finally:
        app.runner.close()
        clear_registered_default_capabilities()


def test_managed_delivery_skips_redundant_bind_task_while_running_and_still_settles(
    world, monkeypatch
):
    """Lock-free fast check avoids re-acquiring ac_bots FOR UPDATE on each running poll."""
    from agentclaw.community.core.acli_clis.repository.models import AcliOperationModel

    app = world()
    app.engine.autorun = None
    bind_calls: list[int] = []
    settle_calls: list[int] = []
    real_bind = CliDeliveryRepository.bind_task
    real_settle = CliDeliveryRepository.settle

    def tracked_bind(self, *, scope, bot_pk, stage, task):
        bind_calls.append(task.id)
        return real_bind(self, scope=scope, bot_pk=bot_pk, stage=stage, task=task)

    def tracked_settle(self, *, scope, bot_pk, stage, task):
        settle_calls.append(task.id)
        return real_settle(self, scope=scope, bot_pk=bot_pk, stage=stage, task=task)

    monkeypatch.setattr(CliDeliveryRepository, "bind_task", tracked_bind)
    monkeypatch.setattr(CliDeliveryRepository, "settle", tracked_settle)

    op = _data(app.client.post(f"{CLIS}?async=true", json={"cli_code": "slow-cli"}), 202)
    # First drain enqueues the operation task and binds it once.
    app.drain(rounds=2)
    assert len(bind_calls) == 1
    assert app.listed()["slow-cli"]["delivery_status"] == "running"

    # Subsequent running polls must skip bind_task via lock-free fast check.
    app.drain(rounds=4)
    assert len(bind_calls) == 1
    assert settle_calls == []

    # Verify lock-free check returns False when task_id is unbound or delivery is still pending.
    delivery_handler = app.worker._registry.get(managed_delivery.CLI_DELIVERY_TASK_TYPE)
    task = delivery_handler.current_task(bot_pk=int(app.bot["id"]), stage=service.PublishStage.DRAFT)
    assert task is not None
    assert delivery_handler.repository.is_task_bound(
        bot_pk=int(app.bot["id"]), stage="draft", task=task
    ) is True

    with app.db.transactional_orm_session() as session:
        session.query(AcliOperationModel).filter_by(operation_id=op["operation_id"]).one().task_id = 0
    assert delivery_handler.repository.is_task_bound(
        bot_pk=int(app.bot["id"]), stage="draft", task=task
    ) is False

    with app.db.transactional_orm_session() as session:
        session.query(AcliOperationModel).filter_by(operation_id=op["operation_id"]).one().task_id = task.id
        session.query(BotCliDelivery).filter_by(
            bot_pk=int(app.bot["id"]), cli_code="slow-cli"
        ).one().status = "pending"
    assert delivery_handler.repository.is_task_bound(
        bot_pk=int(app.bot["id"]), stage="draft", task=task
    ) is False

    # Re-polling while pending calls bind_task again to transition back to running.
    app.drain(rounds=1)
    assert len(bind_calls) == 2
    assert app.listed()["slow-cli"]["delivery_status"] == "running"

    # If operation_id is superseded (last_operation_id != op_id), fast check skips bind_task.
    with app.db.transactional_orm_session() as session:
        session.query(AcliOperationModel).filter_by(operation_id=op["operation_id"]).one().task_id = task.id
        session.query(BotCliDelivery).filter_by(
            bot_pk=int(app.bot["id"]), cli_code="slow-cli"
        ).one().last_operation_id = "superseded-op-id"
    assert delivery_handler.repository.is_task_bound(
        bot_pk=int(app.bot["id"]), stage="draft", task=task
    ) is True

    # Restore last_operation_id, finish engine op, and confirm settle still runs.
    with app.db.transactional_orm_session() as session:
        session.query(BotCliDelivery).filter_by(
            bot_pk=int(app.bot["id"]), cli_code="slow-cli"
        ).one().last_operation_id = op["operation_id"]
    app.engine.finish(app.engine.active["draft"], "succeeded")
    app.drain()
    assert len(bind_calls) == 2
    assert len(settle_calls) == 1
    assert app.listed()["slow-cli"]["delivery_status"] == "succeeded"


@pytest.mark.parametrize("error_code", ["list_failed", "bad_output"])
@pytest.mark.parametrize("delivery_state", ["pending", "running"])
def test_list_bot_clis_degrades_on_transient_list_error_while_delivery_in_flight(
    world, error_code, delivery_state
):
    """GET /clis falls back to DB deliveries on list_failed/bad_output during pending/running delivery."""
    app = world()
    app.engine.autorun = None
    op = _data(app.client.post(f"{CLIS}?async=true", json={"cli_code": "slow-cli"}), 202)
    if delivery_state == "running":
        app.drain(rounds=2)
    assert app.listed()["slow-cli"]["delivery_status"] == delivery_state

    # Transient list_failed / bad_output degrades to DB delivery state while in flight.
    app.engine.errors["list"] = [AcliPortError(error_code, "container busy")]
    listed = app.listed()
    assert listed["slow-cli"]["delivery_status"] == delivery_state
    assert listed["slow-cli"]["desired"] is True
    assert listed["slow-cli"]["last_operation_id"] == op["operation_id"]

    # Existing offline/timeout fallback still returns DB delivery state on managed draft.
    app.engine.errors["list"] = [AcliPortError("not_running", "offline")]
    assert app.listed()["slow-cli"]["delivery_status"] == delivery_state

    # engine_outdated and engine_unsupported MUST still propagate even while in flight!
    app.engine.errors["list"] = [AcliPortError("engine_outdated", "old engine")]
    assert app.client.get(CLIS).status_code == 409
    app.engine.errors["list"] = [AcliPortError("engine_unsupported", "unsupported")]
    assert app.client.get(CLIS).status_code == 501

    # Once delivery settles (no pending/running deliveries), list_failed/bad_output is NOT swallowed.
    app.engine.autorun = "succeeded"
    if "draft" in app.engine.active:
        app.engine.finish(app.engine.active["draft"], "succeeded")
    app.drain()
    assert app.listed()["slow-cli"]["delivery_status"] == "succeeded"
    app.engine.errors["list"] = [AcliPortError(error_code, "container error")]
    failed = app.client.get(CLIS)
    assert failed.status_code == 502
