"""Task-owned dependency-injection bindings for the Todo workbench."""

from __future__ import annotations

from dataclasses import fields
import logging
from typing import Any

from injector import Binder, Injector, Module, inject, provider, singleton

from agentclaw.community.core.repository.implementations.task.todos import (
    TodoProductInteractionRepository,
    TodoArtifactRepository,
    TodoAutoImportRepository,
    TodoProgressProjectionRepository,
    TodoRepository,
    TodoTemplateRepository,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todo_artifacts import (
    TodoArtifactRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_auto_imports import (
    TodoAutoImportRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_product_interactions import (
    TodoProductInteractionRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
    TodoProgressProjectionRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_templates import (
    TodoTemplateRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.executor import (
    ContextCollabExecutor,
    UnavailableContextCollabExecutor,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.repository import (
    ContextCollabRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.forum.shared.protocols import BbsLLMProtocol
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_runner.client.ports import (
    OpenApiBotPort,
    BcsClientPort,
)
from agentclaw.community.core.task.task_runner.client.bcs_bot_token_provider import (
    BcsBotTokenProvider,
    NullBcsBotTokenProvider,
)
from agentclaw.community.core.task.todos.collaboration.context_runtime import (
    TodoContextRuntime,
)
from agentclaw.community.di.config import TaskDispatchConfig
from agentclaw.community.core.task.context_collab.service_api import (
    ContextCollabServiceProtocol,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage import (
    TaskArtifactObjectStoragePlugin,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage_config import (
    TaskArtifactStorageConfig,
)
from agentclaw.community.core.task.todos.artifact_service_protocol import (
    TodoArtifactServiceProtocol,
)
from agentclaw.community.core.task.todos.artifact_query_protocol import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.auto_import_bot_dispatch import (
    TodoAutoImportBotDispatchProtocol,
    TodoAutoImportBotDispatchService,
    UnavailableTodoAutoImportBotDispatch,
)
from agentclaw.community.core.task.todos.auto_import_scheduler import (
    TodoAutoImportScheduler,
)
from agentclaw.community.core.task.todos.auto_import_service_protocol import (
    TodoAutoImportServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_template_lifecycle_protocol import (
    TodoBotTeamTemplateLifecycleProtocol,
)
from agentclaw.community.core.task.todos.collaboration.in_process import (
    InProcessTodoCollaborationAdapter,
)
from agentclaw.community.core.task.todos.collaboration.protocol import (
    TodoCollaborationPort,
)
from agentclaw.community.core.task.todos.execution_protocol import (
    TodoExecutionServiceProtocol,
)
from agentclaw.community.core.task.todos.gate_failure_scheduler import (
    TodoGateFailureScheduler,
)
from agentclaw.community.core.task.todos.product_cancellation_protocol import (
    TodoProductCancellationServiceProtocol,
)
from agentclaw.community.core.task.todos.product_cancellation_scheduler import (
    TodoProductCancellationScheduler,
)
from agentclaw.community.core.task.todos.product_cancellation_service import (
    TodoProductCancellationService,
)
from agentclaw.community.core.task.todos.notification_publisher_protocol import (
    TodoNotificationPublisherProtocol,
)
from agentclaw.community.core.task.todos.platform_auto_progress_projection_service import (
    TodoPlatformAutoProgressProjectionService,
)
from agentclaw.community.core.task.todos.progress_projection_scheduler import (
    TodoProgressProjectionScheduler,
)
from agentclaw.community.core.task.todos.progress_projection_service import (
    TodoProgressProjectionService,
)
from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressLLMProtocol,
    TodoProgressLLMService,
)
from agentclaw.community.core.task.todos.product_creation_protocol import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.product_interaction_protocol import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.core.task.todos.product_interaction_scheduler import (
    TodoProductInteractionScheduler,
)
from agentclaw.community.core.task.todos.product_state_sync_scheduler import (
    TodoProductStateSyncScheduler,
)
from agentclaw.community.core.task.todos.product_state_sync_protocol import (
    TodoProductStateSyncServiceProtocol,
)
from agentclaw.community.core.task.todos.product_state_sync_service import (
    TodoProductStateSyncService,
)
from agentclaw.community.core.task.todos.product_progress_protocol import (
    TodoProductProgressServiceProtocol,
)
from agentclaw.community.core.task.todos.resource_control import TodoResourceControl
from agentclaw.community.core.task.todos.scheduler import TodoScheduler
from agentclaw.community.core.task.todos.stage_outcome_protocol import (
    TodoStageServiceProtocol,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.source_client_protocol import (
    TodoSourceClientProtocol,
)
from agentclaw.community.core.task.todos.source_service_protocol import (
    TodoSourceServiceProtocol,
)
from agentclaw.community.core.task.todos.template_capability_protocol import (
    TodoTemplateCapabilityServiceProtocol,
)
from agentclaw.community.core.task.todos.template_creation_protocol import (
    TodoTemplateCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.template_management_protocol import (
    TodoTemplateManagementServiceProtocol,
)
from agentclaw.community.core.task.todos.services.dima_source_client import (
    DimaSourceClient,
)
from agentclaw.community.core.task.todos.services.todo_artifact_service import (
    TodoArtifactService,
)
from agentclaw.community.core.task.todos.services.todo_artifact_query_service import (
    TodoArtifactQueryService,
)
from agentclaw.community.core.task.todos.services.todo_auto_import_service import (
    TodoAutoImportService,
)
from agentclaw.community.core.task.todos.services.todo_bot_team_service import (
    TodoBotTeamProductCompositionFactory,
    TodoBotTeamService,
)
from agentclaw.community.core.task.todos.services.todo_execution_service import (
    TodoExecutionService,
)
from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
    TodoProductCreationService,
)
from agentclaw.community.core.task.todos.services.todo_notification_publisher import (
    TodoNotificationPublisher,
)
from agentclaw.community.core.task.todos.services.todo_product_interaction_service import (
    TodoProductInteractionService,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    TodoProductProgressService,
)
from agentclaw.community.core.task.todos.services.todo_service import TodoService
from agentclaw.community.core.task.todos.services.todo_source_service import (
    TodoSourceService,
)
from agentclaw.community.core.task.todos.services.todo_stage_service import (
    TodoStageService,
)
from agentclaw.community.core.task.todos.services.todo_template_capability_service import (
    TodoTemplateCapabilityService,
)
from agentclaw.community.core.task.todos.services.todo_template_creation_service import (
    TodoTemplateCreationService,
)
from agentclaw.community.core.task.todos.services.todo_template_service import (
    TodoTemplateService,
)
from agentclaw.community.di.modules.config_module import _as_bool, _as_int, _block
from agentclaw.community.di.modules.task.gate_failure_config import (
    parse_todo_gate_failure_config,
)
from agentclaw.community.di.modules.task.product_cancellation_config import (
    parse_todo_product_cancellation_config,
)
from agentclaw.community.di.todo_config import (
    TodoAutoImportSchedulerConfig,
    TodoDimaSourceConfig,
    TodoProductCancellationSchedulerConfig,
    TodoProductInteractionRetryConfig,
    TodoGateFailureSchedulerConfig,
    TodoProgressProjectionConfig,
    TodoSchedulerConfig,
    TodoStateSyncConfig,
)
from agentclaw.community.plugin_api.cache import CachePlugin
from agentclaw.community.utils.env_utils import get_current_env

logger = logging.getLogger("task.todo")

_TODO_KEYS = frozenset(
    {
        "scheduler",
        "auto_import_scheduler",
        "progress_projection",
        "state_sync",
        "product_interaction_retry",
        "gate_failure_retry",
        "product_cancellation",
        "dima_source",
    }
)
_SCHEDULER_KEYS = frozenset(field.name for field in fields(TodoSchedulerConfig))
_AUTO_IMPORT_SCHEDULER_KEYS = frozenset(
    field.name for field in fields(TodoAutoImportSchedulerConfig)
)
_PROGRESS_PROJECTION_KEYS = frozenset(
    field.name for field in fields(TodoProgressProjectionConfig)
)
_STATE_SYNC_KEYS = frozenset(field.name for field in fields(TodoStateSyncConfig))
_PRODUCT_INTERACTION_RETRY_KEYS = frozenset(
    field.name for field in fields(TodoProductInteractionRetryConfig)
)
_GATE_FAILURE_RETRY_KEYS = frozenset(
    field.name for field in fields(TodoGateFailureSchedulerConfig)
)


class TaskTodoBindings(Module):
    """Compose Todo persistence, services, runtime adapter, and scheduler."""

    def configure(self, binder: Binder) -> None:
        binder.bind(TodoRepositoryProtocol, to=TodoRepository, scope=singleton)
        binder.bind(
            TodoProductInteractionRepositoryProtocol,
            to=TodoProductInteractionRepository,
            scope=singleton,
        )
        binder.bind(
            TodoAutoImportRepositoryProtocol,
            to=TodoAutoImportRepository,
            scope=singleton,
        )
        binder.bind(
            TodoProgressProjectionRepositoryProtocol,
            to=TodoProgressProjectionRepository,
            scope=singleton,
        )
        binder.bind(
            TodoTemplateRepositoryProtocol,
            to=TodoTemplateRepository,
            scope=singleton,
        )
        binder.bind(
            TodoArtifactRepositoryProtocol,
            to=TodoArtifactRepository,
            scope=singleton,
        )
        binder.bind(TodoServiceProtocol, to=TodoService, scope=singleton)
        binder.bind(
            TodoProductCreationServiceProtocol,
            to=TodoProductCreationService,
            scope=singleton,
        )
        binder.bind(
            TodoAutoImportServiceProtocol,
            to=TodoAutoImportService,
            scope=singleton,
        )
        binder.bind(
            TodoNotificationPublisherProtocol,
            to=TodoNotificationPublisher,
            scope=singleton,
        )
        binder.bind(
            TodoProductProgressServiceProtocol,
            to=TodoProductProgressService,
            scope=singleton,
        )
        binder.bind(
            TodoProductInteractionServiceProtocol,
            to=TodoProductInteractionService,
            scope=singleton,
        )
        binder.bind(TodoStageServiceProtocol, to=TodoStageService, scope=singleton)
        binder.bind(
            TodoProductCancellationServiceProtocol,
            to=TodoProductCancellationService,
            scope=singleton,
        )
        binder.bind(
            TodoTemplateCapabilityServiceProtocol,
            to=TodoTemplateCapabilityService,
            scope=singleton,
        )
        binder.bind(
            TodoTemplateManagementServiceProtocol,
            to=TodoTemplateService,
            scope=singleton,
        )
        binder.bind(
            TodoBotTeamTemplateLifecycleProtocol,
            to=TodoTemplateService,
            scope=singleton,
        )
        binder.bind(
            TodoBotTeamProductCompositionFactory,
            to=TodoBotTeamProductCompositionFactory,
            scope=singleton,
        )
        binder.bind(
            TodoBotTeamServiceProtocol,
            to=TodoBotTeamService,
            scope=singleton,
        )
        binder.bind(
            TodoTemplateCreationServiceProtocol,
            to=TodoTemplateCreationService,
            scope=singleton,
        )
        binder.bind(
            TodoSourceClientProtocol,
            to=DimaSourceClient,
            scope=singleton,
        )
        binder.bind(
            TodoSourceServiceProtocol,
            to=TodoSourceService,
            scope=singleton,
        )
        binder.bind(
            TodoExecutionServiceProtocol,
            to=TodoExecutionService,
            scope=singleton,
        )

    @singleton
    @provider
    @inject
    def context_collab_executor(
        self,
        injector: Injector,
        task_dispatch: TaskDispatchConfig,
    ) -> ContextCollabExecutor:
        """Build direct Todo execution with optional legacy BCS compatibility."""
        try:
            openapi_bot = injector.get(OpenApiBotPort)
        except Exception as exc:  # noqa: BLE001 lightweight deployment
            logger.info(
                "[task][context-collab] OpenApiBotPort unavailable: %s",
                exc,
            )
            return UnavailableContextCollabExecutor(str(exc))
        if openapi_bot is None:
            return UnavailableContextCollabExecutor("OpenApiBotPort resolved to None")
        try:
            bcs = injector.get(BcsClientPort)
        except Exception as exc:  # noqa: BLE001 lightweight deployment
            logger.info(
                "[task][context-collab] BcsClientPort unavailable; "
                "legacy group-backed Todo resume disabled: %s",
                exc,
            )
            bcs = None
        try:
            bot_tokens = injector.get(BcsBotTokenProvider)
        except Exception as exc:  # noqa: BLE001 lightweight deployment
            logger.info(
                "[task][context-collab] BcsBotTokenProvider unavailable; "
                "legacy group-backed Todo resume disabled: %s",
                exc,
            )
            bot_tokens = NullBcsBotTokenProvider()
        return ContextCollabExecutor(
            openapi_bot,
            bcs=bcs,
            bot_tokens=bot_tokens,
            backend_url=task_dispatch.backend_url,
        )

    @singleton
    @provider
    def todo_dima_source_config(self) -> TodoDimaSourceConfig:
        default = TodoDimaSourceConfig()
        todo = _mapping(_block("todo"), where="todo")
        _reject_unknown(todo, where="todo", allowed=_TODO_KEYS)
        source = _mapping(todo.get("dima_source", {}), where="todo.dima_source")
        _reject_unknown(
            source,
            where="todo.dima_source",
            allowed=frozenset({"gateway_referer"}),
        )
        referer = source.get("gateway_referer", default.gateway_referer)
        if not isinstance(referer, str):
            raise ValueError("todo.dima_source.gateway_referer must be a string")
        return TodoDimaSourceConfig(gateway_referer=referer.strip())

    @singleton
    @provider
    def todo_scheduler_config(self) -> TodoSchedulerConfig:
        default = TodoSchedulerConfig()
        todo = _mapping(_block("todo"), where="todo")
        _reject_unknown(todo, where="todo", allowed=_TODO_KEYS)
        scheduler = _mapping(todo.get("scheduler", {}), where="todo.scheduler")
        _reject_unknown(
            scheduler,
            where="todo.scheduler",
            allowed=_SCHEDULER_KEYS,
        )

        config = TodoSchedulerConfig(
            enabled=_bool(
                scheduler,
                "enabled",
                default.enabled,
                "todo.scheduler",
            ),
            interval=_bounded_int(
                scheduler,
                "interval",
                default.interval,
                "todo.scheduler",
                minimum=1,
            ),
            batch_size=_bounded_int(
                scheduler,
                "batch_size",
                default.batch_size,
                "todo.scheduler",
                minimum=1,
            ),
            jitter=_bounded_int(
                scheduler,
                "jitter",
                default.jitter,
                "todo.scheduler",
                minimum=0,
            ),
            lock_ttl=_bounded_int(
                scheduler,
                "lock_ttl",
                default.lock_ttl,
                "todo.scheduler",
                minimum=1,
            ),
            heartbeat=_bounded_int(
                scheduler,
                "heartbeat",
                default.heartbeat,
                "todo.scheduler",
                minimum=1,
            ),
        )
        if config.heartbeat >= config.lock_ttl:
            raise ValueError(
                "todo.scheduler.heartbeat must be less than lock_ttl "
                f"({config.heartbeat} >= {config.lock_ttl})"
            )
        return config

    @singleton
    @provider
    def todo_auto_import_scheduler_config(self) -> TodoAutoImportSchedulerConfig:
        default = TodoAutoImportSchedulerConfig()
        todo = _mapping(_block("todo"), where="todo")
        _reject_unknown(todo, where="todo", allowed=_TODO_KEYS)
        scheduler = _mapping(
            todo.get("auto_import_scheduler", {}), where="todo.auto_import_scheduler"
        )
        _reject_unknown(
            scheduler,
            where="todo.auto_import_scheduler",
            allowed=_AUTO_IMPORT_SCHEDULER_KEYS,
        )
        return TodoAutoImportSchedulerConfig(
            enabled=_bool(
                scheduler, "enabled", default.enabled, "todo.auto_import_scheduler"
            ),
            interval=_bounded_int(
                scheduler,
                "interval",
                default.interval,
                "todo.auto_import_scheduler",
                minimum=1,
            ),
            interval_jitter=_bounded_int(
                scheduler,
                "interval_jitter",
                default.interval_jitter,
                "todo.auto_import_scheduler",
                minimum=0,
            ),
            batch_size=_bounded_int(
                scheduler,
                "batch_size",
                default.batch_size,
                "todo.auto_import_scheduler",
                minimum=1,
            ),
            lock_ttl=_bounded_int(
                scheduler,
                "lock_ttl",
                default.lock_ttl,
                "todo.auto_import_scheduler",
                minimum=1,
            ),
        )

    @singleton
    @provider
    @inject
    def todo_auto_import_dispatch(
        self,
        injector: Injector,
        task_dispatch: TaskDispatchConfig,
        bot_repository: BotRepository,
    ) -> TodoAutoImportBotDispatchProtocol:
        try:
            bot = injector.get(OpenApiBotPort)
        except Exception as exc:  # noqa: BLE001 - public columns may omit transport
            logger.info(
                "[task][todo-auto-import] OpenApiBotPort unavailable: %s",
                exc,
            )
            return UnavailableTodoAutoImportBotDispatch(str(exc))
        if bot is None:
            return UnavailableTodoAutoImportBotDispatch(
                "OpenApiBotPort resolved to None"
            )
        return TodoAutoImportBotDispatchService(
            bot,
            bot_repository,
            backend_base_url=task_dispatch.backend_url,
        )

    @singleton
    @provider
    @inject
    def todo_auto_import_scheduler(
        self,
        repository: TodoAutoImportRepositoryProtocol,
        dispatch: TodoAutoImportBotDispatchProtocol,
        cache: CachePlugin,
        config: TodoAutoImportSchedulerConfig,
    ) -> TodoAutoImportScheduler:
        return TodoAutoImportScheduler(repository, dispatch, cache, config)

    @singleton
    @provider
    def todo_progress_projection_config(self) -> TodoProgressProjectionConfig:
        default = TodoProgressProjectionConfig()
        todo = _mapping(_block("todo"), where="todo")
        _reject_unknown(todo, where="todo", allowed=_TODO_KEYS)
        scheduler = _mapping(
            todo.get("progress_projection", {}), where="todo.progress_projection"
        )
        _reject_unknown(
            scheduler,
            where="todo.progress_projection",
            allowed=_PROGRESS_PROJECTION_KEYS,
        )
        config = TodoProgressProjectionConfig(
            enabled=_bool(
                scheduler, "enabled", default.enabled, "todo.progress_projection"
            ),
            interval=_bounded_int(
                scheduler,
                "interval",
                default.interval,
                "todo.progress_projection",
                minimum=1,
            ),
            interval_jitter=_bounded_int(
                scheduler,
                "interval_jitter",
                default.interval_jitter,
                "todo.progress_projection",
                minimum=0,
            ),
            batch_size=_bounded_int(
                scheduler,
                "batch_size",
                default.batch_size,
                "todo.progress_projection",
                minimum=1,
            ),
            lock_ttl=_bounded_int(
                scheduler,
                "lock_ttl",
                default.lock_ttl,
                "todo.progress_projection",
                minimum=1,
            ),
            message_limit=_bounded_int(
                scheduler,
                "message_limit",
                default.message_limit,
                "todo.progress_projection",
                minimum=1,
            ),
        )
        if config.message_limit > 200:
            raise ValueError(
                "todo.progress_projection.message_limit must be at most 200"
            )
        if config.lock_ttl <= config.interval_jitter:
            raise ValueError(
                "todo.progress_projection.lock_ttl must be greater than interval_jitter"
            )
        return config

    @singleton
    @provider
    @inject
    def todo_progress_llm(self, injector: Injector) -> TodoProgressLLMProtocol:
        """Reuse the public BBS completion adapter as a composition detail."""
        return TodoProgressLLMService(injector.get(BbsLLMProtocol))

    @singleton
    @provider
    def todo_progress_projection_service(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
        llm: TodoProgressLLMProtocol,
    ) -> TodoProgressProjectionService:
        return TodoProgressProjectionService(
            todos=todos,
            product_profiles=product_profiles,
            projection=projection,
            llm=llm,
        )

    @singleton
    @provider
    def todo_platform_auto_progress_projection_service(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
        llm: TodoProgressLLMProtocol,
    ) -> TodoPlatformAutoProgressProjectionService:
        return TodoPlatformAutoProgressProjectionService(
            todos=todos,
            product_profiles=product_profiles,
            projection=projection,
            llm=llm,
        )

    @singleton
    @provider
    def todo_progress_projection_scheduler(
        self,
        projection: TodoProgressProjectionService,
        platform_auto_projection: TodoPlatformAutoProgressProjectionService,
        cache: CachePlugin,
        config: TodoProgressProjectionConfig,
    ) -> TodoProgressProjectionScheduler:
        return TodoProgressProjectionScheduler(
            projection, platform_auto_projection, cache, config
        )

    @singleton
    @provider
    def todo_state_sync_config(self) -> TodoStateSyncConfig:
        default = TodoStateSyncConfig()
        todo = _mapping(_block("todo"), where="todo")
        _reject_unknown(todo, where="todo", allowed=_TODO_KEYS)
        scheduler = _mapping(todo.get("state_sync", {}), where="todo.state_sync")
        _reject_unknown(
            scheduler,
            where="todo.state_sync",
            allowed=_STATE_SYNC_KEYS,
        )
        config = TodoStateSyncConfig(
            enabled=_bool(scheduler, "enabled", default.enabled, "todo.state_sync"),
            interval=_bounded_int(
                scheduler,
                "interval",
                default.interval,
                "todo.state_sync",
                minimum=1,
            ),
            interval_jitter=_bounded_int(
                scheduler,
                "interval_jitter",
                default.interval_jitter,
                "todo.state_sync",
                minimum=0,
            ),
            batch_size=_bounded_int(
                scheduler,
                "batch_size",
                default.batch_size,
                "todo.state_sync",
                minimum=1,
            ),
            lock_ttl=_bounded_int(
                scheduler,
                "lock_ttl",
                default.lock_ttl,
                "todo.state_sync",
                minimum=1,
            ),
        )
        if config.lock_ttl <= config.interval_jitter:
            raise ValueError(
                "todo.state_sync.lock_ttl must be greater than interval_jitter"
            )
        return config

    @singleton
    @provider
    def todo_product_cancellation_config(self) -> TodoProductCancellationSchedulerConfig:
        return parse_todo_product_cancellation_config(_block("todo"))

    @singleton
    @provider
    def todo_product_cancellation_scheduler(
        self,
        cancellations: TodoProductCancellationServiceProtocol,
        cache: CachePlugin,
        config: TodoProductCancellationSchedulerConfig,
    ) -> TodoProductCancellationScheduler:
        return TodoProductCancellationScheduler(cancellations, cache, config)

    @singleton
    @provider
    def todo_product_state_sync_service(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        notifications: TodoNotificationPublisherProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        interactions: TodoProductInteractionServiceProtocol,
    ) -> TodoProductStateSyncServiceProtocol:
        return TodoProductStateSyncService(
            todos=todos,
            product_profiles=product_profiles,
            notifications=notifications,
            bot_teams=bot_teams,
            interactions=interactions,
        )

    @singleton
    @provider
    def todo_product_state_sync_scheduler(
        self,
        sync: TodoProductStateSyncServiceProtocol,
        cache: CachePlugin,
        config: TodoStateSyncConfig,
    ) -> TodoProductStateSyncScheduler:
        return TodoProductStateSyncScheduler(sync, cache, config)

    @singleton
    @provider
    def todo_product_interaction_retry_config(
        self,
    ) -> TodoProductInteractionRetryConfig:
        default = TodoProductInteractionRetryConfig()
        todo = _mapping(_block("todo"), where="todo")
        _reject_unknown(todo, where="todo", allowed=_TODO_KEYS)
        scheduler = _mapping(
            todo.get("product_interaction_retry", {}),
            where="todo.product_interaction_retry",
        )
        _reject_unknown(
            scheduler,
            where="todo.product_interaction_retry",
            allowed=_PRODUCT_INTERACTION_RETRY_KEYS,
        )
        config = TodoProductInteractionRetryConfig(
            enabled=_bool(
                scheduler,
                "enabled",
                default.enabled,
                "todo.product_interaction_retry",
            ),
            interval=_bounded_int(
                scheduler,
                "interval",
                default.interval,
                "todo.product_interaction_retry",
                minimum=1,
            ),
            interval_jitter=_bounded_int(
                scheduler,
                "interval_jitter",
                default.interval_jitter,
                "todo.product_interaction_retry",
                minimum=0,
            ),
            batch_size=_bounded_int(
                scheduler,
                "batch_size",
                default.batch_size,
                "todo.product_interaction_retry",
                minimum=1,
            ),
            lock_ttl=_bounded_int(
                scheduler,
                "lock_ttl",
                default.lock_ttl,
                "todo.product_interaction_retry",
                minimum=1,
            ),
        )
        if config.lock_ttl <= config.interval_jitter:
            raise ValueError(
                "todo.product_interaction_retry.lock_ttl must be greater than "
                "interval_jitter"
            )
        return config

    @singleton
    @provider
    def todo_product_interaction_scheduler(
        self,
        interactions: TodoProductInteractionServiceProtocol,
        cache: CachePlugin,
        config: TodoProductInteractionRetryConfig,
    ) -> TodoProductInteractionScheduler:
        return TodoProductInteractionScheduler(interactions, cache, config)

    @singleton
    @provider
    def todo_gate_failure_config(self) -> TodoGateFailureSchedulerConfig:
        return parse_todo_gate_failure_config(_block("todo"))

    @singleton
    @provider
    def todo_gate_failure_scheduler(
        self,
        interactions: TodoProductInteractionServiceProtocol,
        cache: CachePlugin,
        config: TodoGateFailureSchedulerConfig,
    ) -> TodoGateFailureScheduler:
        return TodoGateFailureScheduler(interactions, cache, config)

    @singleton
    @provider
    @inject
    def todo_artifact_service(
        self,
        repository: TodoRepositoryProtocol,
        artifact_repository: TodoArtifactRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
        collaboration: TodoCollaborationPort,
        storage_config: TaskArtifactStorageConfig,
        injector: Injector,
    ) -> TodoArtifactServiceProtocol:
        storage: TaskArtifactObjectStoragePlugin | None = None
        try:
            storage = injector.get(TaskArtifactObjectStoragePlugin)
        except Exception:  # noqa: BLE001 -- optional storage seam may be unbound
            storage = None
        return TodoArtifactService(
            repository=repository,
            artifact_repository=artifact_repository,
            space_access=space_access,
            collaboration=collaboration,
            storage=storage,
            storage_config=storage_config,
        )

    @singleton
    @provider
    def todo_artifact_query_service(
        self,
        todos: TodoServiceProtocol,
        repository: TodoRepositoryProtocol,
        artifacts: TodoArtifactServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
        context_artifacts: ContextCollabArtifactObjectFileServiceProtocol,
    ) -> TodoArtifactQueryServiceProtocol:
        return TodoArtifactQueryService(
            todos=todos,
            repository=repository,
            artifacts=artifacts,
            product_profiles=product_profiles,
            context_artifacts=context_artifacts,
        )

    @singleton
    @provider
    @inject
    def todo_collaboration_port(
        self,
        context_collab: ContextCollabServiceProtocol,
        repository: ContextCollabRepositoryProtocol,
        executor: ContextCollabExecutor,
    ) -> TodoCollaborationPort:
        return InProcessTodoCollaborationAdapter(
            context_collab,
            TodoContextRuntime(context_collab, repository, executor),
        )

    @singleton
    @provider
    @inject
    def todo_scheduler(
        self,
        repository: TodoRepositoryProtocol,
        creation: TodoProductCreationServiceProtocol,
        cache: CachePlugin,
        config: TodoSchedulerConfig,
        configs: TaskConfigRepositoryProtocol,
    ) -> TodoScheduler:
        resources = TodoResourceControl(repository, configs, get_current_env())
        return TodoScheduler(repository, creation, cache, config, resources)


def _mapping(value: Any, *, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a mapping")
    return dict(value)


def _reject_unknown(
    block: dict[str, Any],
    *,
    where: str,
    allowed: frozenset[str],
) -> None:
    unknown = sorted(str(key) for key in block if str(key) not in allowed)
    if unknown:
        raise ValueError(
            f"unknown {where} key(s) " + ", ".join(repr(key) for key in unknown)
        )


def _bool(
    block: dict[str, Any],
    key: str,
    fallback: bool,
    where: str,
) -> bool:
    if key not in block:
        return fallback
    try:
        return _as_bool(block[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}.{key} must be a boolean") from exc


def _bounded_int(
    block: dict[str, Any],
    key: str,
    fallback: int,
    where: str,
    *,
    minimum: int,
) -> int:
    if key not in block:
        return fallback
    try:
        value = _as_int(block[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}.{key} must be an integer") from exc
    if value < minimum:
        raise ValueError(f"{where}.{key} must be at least {minimum}")
    return value


__all__ = ["TaskTodoBindings"]
