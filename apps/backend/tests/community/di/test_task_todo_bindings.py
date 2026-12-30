from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import pytest
from injector import Injector, Module, provider, singleton

from agentclaw.community.core.repository.implementations.task.todos import (
    TodoTemplateRepository,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.kernel.lifecycle import discover_lifecycle_participants
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todo_bot_team_review_notifications import (
    TodoBotTeamReviewNotificationRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_templates import (
    TodoTemplateRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_followers import (
    TodoFollowerRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.l6_products.operations.collaboration_creation import (
    ContextCollabService,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_review_notify_protocol import (
    TodoBotTeamReviewNotifyServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_review_notify_scheduler import (
    TodoBotTeamReviewNotifyScheduler,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.product_interaction_protocol import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.core.task.todos.product_state_sync_protocol import (
    TodoProductStateSyncServiceProtocol,
)
from agentclaw.community.core.task.todos.product_state_sync_service import (
    TodoProductStateSyncService,
)
from agentclaw.community.core.task.todos.notification_publisher_protocol import (
    TodoNotificationPublisherProtocol,
)
from agentclaw.community.core.task.todos.services.todo_notification_publisher import (
    TodoNotificationPublisher,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.todos.bot_team_review_notify_service import (
    TodoBotTeamReviewNotifyService,
)
from agentclaw.community.core.task.todos.product_cancellation_protocol import (
    TodoProductCancellationServiceProtocol,
)
from agentclaw.community.core.task.todos.product_cancellation_scheduler import (
    TodoProductCancellationScheduler,
)
from agentclaw.community.core.task.todos.product_creation_protocol import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.resource_control import TodoResourceControl
from agentclaw.community.core.task.todos.scheduler import TodoScheduler
from agentclaw.community.plugin_api.cache import CachePlugin
from agentclaw.community.core.task.task_discovery.frontend_url import (
    ConfigFrontendUrlProvider,
)
from agentclaw.community.core.repository.protocols.work_orders import (
    WorkOrderRepositoryProtocol,
)
from agentclaw.community.plugin_api.notify_sender import (
    NotifySenderPlugin,
    QUALIFIER_BBS_DIGEST,
)
from agentclaw.community.core.task.todos.bot_team_template_lifecycle_protocol import (
    TodoBotTeamTemplateLifecycleProtocol,
)
from agentclaw.community.core.task.todos.template_management_protocol import (
    TodoTemplateManagementServiceProtocol,
)
from agentclaw.community.core.task.todos.collaboration.in_process import (
    InProcessTodoCollaborationAdapter,
)
from agentclaw.community.core.task.todos.services.dima_source_client import (
    DimaSourceClient,
)
from agentclaw.community.core.task.todos.services.todo_source_service import (
    TodoSourceService,
)
from agentclaw.community.core.task.todos.source_client_protocol import (
    TodoSourceClientProtocol,
)
from agentclaw.community.core.task.todos.source_service_protocol import (
    TodoSourceServiceProtocol,
)
from agentclaw.community.di import todo_config
from agentclaw.community.di.modules.task import bot_team_review_notify_config
from agentclaw.community.di.modules.task import todo_bindings
from agentclaw.community.di.modules.task.todo_bindings import (
    TaskTodoBindings,
)
from agentclaw.community.di.todo_config import (
    TodoAutoImportSchedulerConfig,
    TodoDimaSourceConfig,
    TodoProgressProjectionConfig,
    TodoSchedulerConfig,
    TodoStateSyncConfig,
    TodoGateFailureSchedulerConfig,
    TodoProductCancellationSchedulerConfig,
    TodoBotTeamReviewNotifySchedulerConfig,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.http_client import HttpClient, QUALIFIER_GENERAL
from agentclaw.community.plugin_api.mcp_center import MCPCenterPlugin


class _InstanceModule(Module):
    def __init__(self, instances: dict[type, object]):
        self._instances = instances

    def configure(self, binder):
        for interface, instance in self._instances.items():
            binder.bind(interface, to=instance)


ROOT = Path(__file__).resolve().parents[3]


def _patch_block(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    monkeypatch.setattr(todo_bindings, "_block", lambda _name: value)


def test_todo_scheduler_config_defaults_to_enabled():
    assert TodoSchedulerConfig() == TodoSchedulerConfig(
        enabled=True,
        interval=60,
        batch_size=50,
        jitter=5,
        lock_ttl=240,
        heartbeat=45,
    )


def test_task_todo_bindings_parse_dima_source_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(
        monkeypatch,
        {"dima_source": {"gateway_referer": " https://console.example/ "}},
    )

    assert TaskTodoBindings().todo_dima_source_config() == TodoDimaSourceConfig(
        gateway_referer="https://console.example/"
    )


def test_task_todo_bindings_parse_scheduler_config(monkeypatch: pytest.MonkeyPatch):
    _patch_block(
        monkeypatch,
        {
            "scheduler": {
                "enabled": True,
                "interval": "30",
                "batch_size": "25",
                "jitter": 0,
                "lock_ttl": 90,
                "heartbeat": 20,
            }
        },
    )

    assert TaskTodoBindings().todo_scheduler_config() == TodoSchedulerConfig(
        enabled=True,
        interval=30,
        batch_size=25,
        jitter=0,
        lock_ttl=90,
        heartbeat=20,
    )


@pytest.mark.parametrize(
    "block,match",
    [
        ({"unknown": {}}, "unknown todo key"),
        ({"scheduler": {"typo": 1}}, "unknown todo.scheduler key"),
        ({"scheduler": {"enabled": "maybe"}}, "must be a boolean"),
        ({"scheduler": {"batch_size": 0}}, "must be at least 1"),
        (
            {"scheduler": {"heartbeat": 60, "lock_ttl": 60}},
            "heartbeat must be less than lock_ttl",
        ),
    ],
)
def test_task_todo_bindings_reject_invalid_scheduler_config(
    monkeypatch: pytest.MonkeyPatch,
    block: Any,
    match: str,
):
    _patch_block(monkeypatch, block)

    with pytest.raises(ValueError, match=match):
        TaskTodoBindings().todo_scheduler_config()


def test_task_todo_bindings_parse_auto_import_scheduler_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(
        monkeypatch,
        {
            "auto_import_scheduler": {
                "enabled": False,
                "interval": "600",
                "interval_jitter": "2",
                "batch_size": "25",
                "lock_ttl": "900",
            }
        },
    )

    assert TaskTodoBindings().todo_auto_import_scheduler_config() == (
        TodoAutoImportSchedulerConfig(
            enabled=False,
            interval=600,
            interval_jitter=2,
            batch_size=25,
            lock_ttl=900,
        )
    )


def test_task_todo_bindings_parse_progress_projection_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(
        monkeypatch,
        {
            "progress_projection": {
                "enabled": True,
                "interval": "60",
                "interval_jitter": "1",
                "batch_size": "20",
                "lock_ttl": "120",
                "message_limit": "100",
            }
        },
    )

    assert TaskTodoBindings().todo_progress_projection_config() == (
        TodoProgressProjectionConfig(
            enabled=True,
            interval=60,
            interval_jitter=1,
            batch_size=20,
            lock_ttl=120,
            message_limit=100,
        )
    )


def test_task_todo_bindings_reject_invalid_progress_projection_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(monkeypatch, {"progress_projection": {"message_limit": 201}})

    with pytest.raises(ValueError, match="message_limit must be at most 200"):
        TaskTodoBindings().todo_progress_projection_config()


def test_task_todo_bindings_parse_state_sync_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(
        monkeypatch,
        {
            "state_sync": {
                "enabled": True,
                "interval": "30",
                "interval_jitter": "1",
                "batch_size": "20",
                "lock_ttl": "90",
            }
        },
    )

    assert TaskTodoBindings().todo_state_sync_config() == TodoStateSyncConfig(
        enabled=True,
        interval=30,
        interval_jitter=1,
        batch_size=20,
        lock_ttl=90,
    )


def test_task_todo_bindings_reject_invalid_state_sync_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(monkeypatch, {"state_sync": {"lock_ttl": 1, "interval_jitter": 2}})

    with pytest.raises(
        ValueError,
        match="todo.state_sync.lock_ttl must be greater than interval_jitter",
    ):
        TaskTodoBindings().todo_state_sync_config()


def test_task_todo_bindings_parse_gate_failure_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(
        monkeypatch,
        {
            "gate_failure_retry": {
                "enabled": False,
                "interval": "3",
                "interval_jitter": "1",
                "batch_size": "5",
                "lock_ttl": "360",
            }
        },
    )

    assert TaskTodoBindings().todo_gate_failure_config() == (
        TodoGateFailureSchedulerConfig(
            enabled=False,
            interval=3,
            interval_jitter=1,
            batch_size=5,
            lock_ttl=360,
        )
    )


@pytest.mark.parametrize(
    "block,match",
    [
        (
            {"gate_failure_retry": {"lock_ttl": 1, "interval_jitter": 2}},
            "todo.gate_failure_retry.lock_ttl must be greater than interval_jitter",
        ),
        ({"gate_failure_retry": {"typo": 1}}, "unknown todo.gate_failure_retry key"),
    ],
)
def test_task_todo_bindings_reject_invalid_gate_failure_config(
    monkeypatch: pytest.MonkeyPatch,
    block: Any,
    match: str,
) -> None:
    _patch_block(monkeypatch, block)

    with pytest.raises(ValueError, match=match):
        TaskTodoBindings().todo_gate_failure_config()


def test_task_todo_bindings_parse_product_cancellation_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_block(
        monkeypatch,
        {
            "product_cancellation": {
                "enabled": False,
                "interval": "3",
                "interval_jitter": "1",
                "batch_size": "5",
                "lock_ttl": "360",
            }
        },
    )

    assert TaskTodoBindings().todo_product_cancellation_config() == (
        TodoProductCancellationSchedulerConfig(
            enabled=False,
            interval=3,
            interval_jitter=1,
            batch_size=5,
            lock_ttl=360,
        )
    )


@pytest.mark.parametrize(
    "block,match",
    [
        (
            {"product_cancellation": {"lock_ttl": 1, "interval_jitter": 2}},
            "todo.product_cancellation.lock_ttl must be greater than interval_jitter",
        ),
        (
            {"product_cancellation": {"typo": 1}},
            "unknown todo.product_cancellation key",
        ),
    ],
)
def test_task_todo_bindings_reject_invalid_product_cancellation_config(
    monkeypatch: pytest.MonkeyPatch,
    block: Any,
    match: str,
) -> None:
    _patch_block(monkeypatch, block)

    with pytest.raises(ValueError, match=match):
        TaskTodoBindings().todo_product_cancellation_config()


def test_task_module_installs_task_owned_todo_bindings():
    source = (ROOT / "src/agentclaw/community/di/modules/task_module.py").read_text()

    assert (
        "from agentclaw.community.di.modules.task.todo_bindings import TaskTodoBindings"
    ) in source
    assert "binder.install(TaskTodoBindings())" in source


def test_container_does_not_install_peer_todo_module():
    source = (ROOT / "src/agentclaw/community/di/container.py").read_text()

    assert "TodoModule" not in source
    assert "todo_module" not in source


def test_config_type_stays_in_dedicated_todo_config_module():
    assert todo_config.TodoSchedulerConfig is TodoSchedulerConfig


def test_task_todo_bindings_wire_in_process_collaboration_adapter():
    context_collab = object.__new__(ContextCollabService)

    repository, executor = object(), object()
    adapter = TaskTodoBindings().todo_collaboration_port(
        context_collab, repository, executor
    )

    assert isinstance(adapter, InProcessTodoCollaborationAdapter)
    assert adapter._service is context_collab
    assert adapter._runtime._service is context_collab
    assert adapter._runtime._repository is repository
    assert adapter._runtime._executor is executor


def test_task_todo_bindings_expose_product_cancellation_scheduler_to_lifecycle():
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    TodoProductCancellationServiceProtocol: object(),
                    CachePlugin: object(),
                    TodoProductCancellationSchedulerConfig: (
                        TodoProductCancellationSchedulerConfig()
                    ),
                }
            ),
        ]
    )

    participants = discover_lifecycle_participants(injector)

    assert any(
        isinstance(participant, TodoProductCancellationScheduler)
        for participant in participants
    )



def test_task_todo_bindings_resolve_bot_team_review_notify_scheduler():
    notifications, cache = object(), object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    TodoBotTeamReviewNotifyServiceProtocol: notifications,
                    CachePlugin: cache,
                    TodoBotTeamReviewNotifySchedulerConfig: (
                        TodoBotTeamReviewNotifySchedulerConfig()
                    ),
                }
            ),
        ]
    )

    scheduler = injector.get(TodoBotTeamReviewNotifyScheduler)

    assert isinstance(scheduler, TodoBotTeamReviewNotifyScheduler)
    assert scheduler._service is notifications
    assert scheduler._cache is cache


def test_task_todo_bindings_resolve_bot_team_review_repository_and_service():
    repository = object()
    bot_port = object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    DatabasePlugin: object(),
                    TodoRepositoryProtocol: object(),
                    ProductProfileServiceProtocol: object(),
                    TodoBotTeamServiceProtocol: object(),
                    SpaceAccessServiceProtocol: object(),
                    BotRepository: object(),
                    ConfigFrontendUrlProvider: object(),
                    OpenApiBotPort: bot_port,
                    TodoBotTeamReviewNotificationRepositoryProtocol: repository,
                }
            ),
        ]
    )

    service = injector.get(TodoBotTeamReviewNotifyServiceProtocol)

    assert isinstance(service, TodoBotTeamReviewNotifyService)
    assert service._bot_port is bot_port
    assert service._notifications is repository


def test_task_todo_bindings_resolve_template_repository_and_service():
    repository_module = _InstanceModule({DatabasePlugin: object()})
    repository_injector = Injector([TaskTodoBindings(), repository_module])
    repository = repository_injector.get(TodoTemplateRepositoryProtocol)

    assert isinstance(repository, TodoTemplateRepository)
    assert repository._codec is not None

    repository_module = _InstanceModule(
        {
            TodoTemplateRepositoryProtocol: repository,
            SpaceAccessServiceProtocol: object(),
        }
    )
    service_injector = Injector([TaskTodoBindings(), repository_module])
    service = service_injector.get(TodoTemplateManagementServiceProtocol)
    bot_team_lifecycle = service_injector.get(TodoBotTeamTemplateLifecycleProtocol)

    assert service._repository is repository
    assert service._space_access is not None
    assert bot_team_lifecycle._repository is repository


def test_task_todo_bindings_resolve_product_state_sync_service():
    """The targeted Product route must receive a fully constructed sync service."""
    todos, product_profiles, notifications = object(), object(), object()
    bot_teams, interactions = object(), object()
    followers, space_access = object(), object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    TodoRepositoryProtocol: todos,
                    ProductProfileServiceProtocol: product_profiles,
                    TodoNotificationPublisherProtocol: notifications,
                    TodoBotTeamServiceProtocol: bot_teams,
                    TodoProductInteractionServiceProtocol: interactions,
                    TodoFollowerRepositoryProtocol: followers,
                    SpaceAccessServiceProtocol: space_access,
                }
            ),
        ]
    )

    service = injector.get(TodoProductStateSyncServiceProtocol)

    assert isinstance(service, TodoProductStateSyncService)
    assert service._todos is todos
    assert service._product_profiles is product_profiles
    assert service._notifications is notifications
    assert service._bot_teams is bot_teams
    assert service._interactions is interactions
    assert service._followers is followers
    assert service._space_access is space_access


def test_task_todo_bindings_resolve_product_cancellation_scheduler():
    cancellations = object()
    cache = object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    TodoProductCancellationServiceProtocol: cancellations,
                    CachePlugin: cache,
                    TodoProductCancellationSchedulerConfig: (
                        TodoProductCancellationSchedulerConfig()
                    ),
                }
            ),
        ]
    )

    scheduler = injector.get(TodoProductCancellationScheduler)

    assert isinstance(scheduler, TodoProductCancellationScheduler)
    assert scheduler._cancellations is cancellations
    assert scheduler._cache is cache


class _BbsQualifyingSenderModule(Module):
    def __init__(self, sender: object):
        self._sender = sender

    @singleton
    @provider
    def bbs_dingtalk_sender(
        self,
    ) -> Annotated[NotifySenderPlugin, QUALIFIER_BBS_DIGEST]:
        return self._sender


def test_todo_notification_publisher_uses_bbs_dingtalk_sender():
    """Todos reuse the BBS-owned DingTalk application, not task discovery."""
    sender = object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _BbsQualifyingSenderModule(sender),
            _InstanceModule(
                {
                    WorkOrderRepositoryProtocol: object(),
                    ConfigFrontendUrlProvider: ConfigFrontendUrlProvider(),
                }
            ),
        ]
    )

    service = injector.get(TodoNotificationPublisherProtocol)

    assert isinstance(service, TodoNotificationPublisher)
    assert service._external_sender is sender


def test_task_todo_bindings_resolve_source_client_and_service():
    """Source import bindings survive alongside the Todo collaboration runtime."""
    center, http = object(), object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    MCPCenterPlugin: center,
                    Annotated[HttpClient, QUALIFIER_GENERAL]: http,
                    TodoDimaSourceConfig: TodoDimaSourceConfig(),
                    TodoRepositoryProtocol: object(),
                    SpaceAccessServiceProtocol: object(),
                }
            ),
        ]
    )

    client = injector.get(TodoSourceClientProtocol)
    service = injector.get(TodoSourceServiceProtocol)

    assert isinstance(client, DimaSourceClient)
    assert isinstance(service, TodoSourceService)
    assert client is injector.get(TodoSourceClientProtocol)
    assert service is injector.get(TodoSourceServiceProtocol)
    assert client._center is center
    assert client._http is http
    assert client._config == TodoDimaSourceConfig()
    assert service._client is client


def test_task_todo_bindings_wire_scheduler_resource_control(monkeypatch):
    monkeypatch.setattr(todo_bindings, "get_current_env", lambda: "test")
    todos, creation, cache, configs = object(), object(), object(), object()
    injector = Injector(
        [
            TaskTodoBindings(),
            _InstanceModule(
                {
                    TodoRepositoryProtocol: todos,
                    TodoProductCreationServiceProtocol: creation,
                    CachePlugin: cache,
                    TaskConfigRepositoryProtocol: configs,
                    TodoSchedulerConfig: TodoSchedulerConfig(enabled=False),
                }
            ),
        ]
    )

    scheduler = injector.get(TodoScheduler)

    assert isinstance(scheduler._resources, TodoResourceControl)
    assert scheduler._resources._repository is todos
    assert scheduler._resources._configs is configs
    assert scheduler._resources._env == "test"
    assert scheduler._creation is creation
    assert scheduler._cache is cache


def test_task_todo_bindings_parse_bot_team_review_notify_config() -> None:
    assert bot_team_review_notify_config.parse_todo_bot_team_review_notify_config({
        "bot_team_review_notify": {
            "enabled": False,
            "interval": "10",
            "interval_jitter": "1",
            "batch_size": "20",
            "lock_ttl": "420",
        }
    }) == (
        TodoBotTeamReviewNotifySchedulerConfig(
            enabled=False,
            interval=10,
            interval_jitter=1,
            batch_size=20,
            lock_ttl=420,
        )
    )


@pytest.mark.parametrize(
    "block,match",
    [
        (
            {"bot_team_review_notify": {"lock_ttl": 1, "interval_jitter": 2}},
            "todo.bot_team_review_notify.lock_ttl must be greater than interval_jitter",
        ),
        (
            {"bot_team_review_notify": {"typo": 1}},
            "unknown todo.bot_team_review_notify key",
        ),
    ],
)
def test_task_todo_bindings_reject_invalid_bot_team_review_notify_config(
    block: Any,
    match: str,
) -> None:
    with pytest.raises(ValueError, match=match):
        bot_team_review_notify_config.parse_todo_bot_team_review_notify_config(block)
