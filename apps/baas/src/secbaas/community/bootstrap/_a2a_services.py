from __future__ import annotations

from typing import Any

from dependency_injector import containers, providers

from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.core.repository.bot_run_queue import (
    BotRunQueueRepository,
)
from secbaas.community.core.repository.bot_run_queue_chunk import (
    BotRunQueueChunkRepository,
)
from secbaas.community.core.service.a2a import (
    A2aEventStore,
    A2aGatewayService,
    A2aRunDispatcher,
    A2aRunExecutor,
    A2aTaskEngine,
    BotWssA2aTargetResolver,
    RequestExecutorRouter,
)
from secbaas.community.core.service.bot_run import (
    BaasBotServiceConfig,
    BotBindingResolver,
    BotEngineAdapterRegistry,
    ResultGuardExecutor,
    SerializingExecutor,
)
from secbaas.community.core.service.bot_runtime.dispatcher import (
    DefaultBotWssDispatcher,
)
from secbaas.community.core.service.distributed_lock import DistributedLockService
from secbaas.community.spi.a2a import A2aGatewayPlugin


class A2aServiceContainer(containers.DeclarativeContainer):
    """Assemble the generic A2A gateway around the existing run worker."""

    plugin = providers.Dependency(A2aGatewayPlugin)
    bot_run_repository = providers.Dependency(BotRunRepository)
    bot_run_queue_repository = providers.Dependency(BotRunQueueRepository)
    bot_run_queue_chunk_repository = providers.Dependency(BotRunQueueChunkRepository)
    message_executor: providers.Dependency[Any] = providers.Dependency()
    distributed_lock_service = providers.Dependency(DistributedLockService)
    bot_binding_resolver = providers.Dependency(BotBindingResolver)
    bot_wss_dispatcher = providers.Dependency(DefaultBotWssDispatcher)
    engine_adapter_registry = providers.Dependency(BotEngineAdapterRegistry)
    bot_service_config = providers.Dependency(BaasBotServiceConfig)

    target_resolver = providers.Singleton(
        BotWssA2aTargetResolver,
        binding_resolver=bot_binding_resolver,
        wss_resolver=bot_wss_dispatcher,
        engine_adapter_registry=engine_adapter_registry,
        config=bot_service_config,
    )

    gateway_service = providers.Singleton(
        A2aGatewayService,
        plugin=plugin,
        target_resolver=target_resolver,
    )

    event_store = providers.Singleton(
        A2aEventStore,
        chunk_repository=bot_run_queue_chunk_repository,
    )

    run_dispatcher = providers.Singleton(
        A2aRunDispatcher,
        run_repository=bot_run_repository,
        queue_repository=bot_run_queue_repository,
        event_store=event_store,
    )

    task_engine = providers.Singleton(
        A2aTaskEngine,
        run_repository=bot_run_repository,
        queue_repository=bot_run_queue_repository,
        event_store=event_store,
    )

    run_executor = providers.Singleton(
        A2aRunExecutor,
        run_repository=bot_run_repository,
        gateway_service=gateway_service,
        event_store=event_store,
    )

    serializing_executor = providers.Singleton(
        SerializingExecutor,
        inner=run_executor,
        lock_service=distributed_lock_service,
    )

    result_guard_executor = providers.Singleton(
        ResultGuardExecutor,
        inner=serializing_executor,
        run_repository=bot_run_repository,
    )

    request_executor_router = providers.Singleton(
        RequestExecutorRouter,
        message_executor=message_executor,
        a2a_executor=result_guard_executor,
    )
