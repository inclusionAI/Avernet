from dependency_injector import containers, providers

from secbaas.community.adapters.web.lifecycle import AsyncCloseableLifecycle
from secbaas.community.adapters.web.routers.a2a import A2aGatewayRouteRegistrar
from secbaas.community.api.a2a import A2aGatewayConfig
from secbaas.community.api.publish_manage import PublishService
from secbaas.community.core.service.device_manage import (
    ArcaScheduleAwareDeviceService,
)
from secbaas.community.core.service.paas import DeviceCallbackHandler
from secbaas.community.core.service.paas.desktop import ConnectionManager
from secbaas.community.logger import get_logger

from ._core_repository import CoreRepositoryContainer
from ._core_services import CoreServiceContainer
from ._core_tasks import CoreTaskContainer
from ._cron import CronLifecycle
from ._lifecycle import (
    DatabaseManagerLifecycle,
    Lifecycle,
    LocalProcessManagerLifecycle,
)


def _lazy_publish_service() -> PublishService:
    """Resolve the publish_service from the live ApplicationContainer services.

    Referenced lazily (at device-callback time) to break the
    ``device_service ↔ publish_service`` object-graph cycle: publish service is
    only resolved when a callback actually fires, not during container resolution.
    Uses the live container singleton via ``get_container()`` so config/Selector
    overrides applied at bootstrap are visible.
    """
    from secbaas.community.bootstrap import get_container

    return get_container().services.publish_service()


# Enterprise registers extra plugin options via plugin_registry at import
# time. PluginContainer reads from the registry to build its Selectors, so
# no enterprise import is needed here.
from .plugins import PluginContainer  # noqa: E402

logger = get_logger("bootstrap")


def _provider_label(provider) -> str:
    """Human-readable label: ``Singleton → DefaultPublishAdminService``."""
    label = type(provider).__name__
    cls = getattr(provider, "cls", None)
    if cls:
        return f"{label} → {cls.__name__}"
    provides = getattr(provider, "provides", None)
    if provides is not None and provides is not provider:
        if isinstance(provides, type):
            return f"{label} → {provides.__name__}"
        return f"{label} → {provides!r}"
    return label


def _render_provider_tree(
    container: containers.DeclarativeContainer, indent: str = ""
) -> list[str]:
    """Recursively render provider name → type lines."""
    lines = []
    for name, provider in container.providers.items():
        if isinstance(provider, providers.Container):
            sub = provider()
            lines.append(f"{indent}  {name}: Container")
            lines.extend(_render_provider_tree(sub, indent + "    "))
        elif isinstance(provider, providers.Configuration):
            lines.append(f"{indent}  {name}: Configuration")
        elif isinstance(provider, providers.Dependency):
            lines.append(f"{indent}  {name}: Dependency")
        elif isinstance(provider, providers.Selector):
            lines.append(f"{indent}  {name}: Selector")
        else:
            lines.append(f"{indent}  {name}: {_provider_label(provider)}")
    return lines


def _log_container_components(container: containers.DeclarativeContainer) -> None:
    """Log all registered provider names, types, and provided class names."""
    lines = _render_provider_tree(container)
    if lines:
        logger.info("Container components:\n%s", "\n".join(lines))


def _select_renewal_task(engine, legacy_task, deadline_task):
    """Return the active renewal task based on config.renewal_scheduler.engine.

    Per D-04: if/else branch (not Plugin Selector).  When engine="legacy"
    (the default), DeviceTtlTimerTask is registered as before.  When
    engine="deadline", the deadline task provider (default: the
    ``deadline_renewal_task`` provider; registry resolution was removed
    with the task_registry in 05.2-07) replaces it in the cron list.

    None defense: an engine="deadline" configuration whose deadline task
    provider resolves to None falls back to legacy with a warning instead
    of mounting None into the AppScheduler.

    Phase 7 cleanup will delete this function and the legacy branch.
    """
    if engine == "deadline":
        if deadline_task is None:
            logger.warning(
                "renewal_scheduler.engine='deadline' but no deadline task "
                "registered — falling back to legacy"
            )
            return legacy_task
        return deadline_task
    return legacy_task


class ApplicationContainer(containers.DeclarativeContainer):
    config = providers.Configuration()

    repository = providers.Container(CoreRepositoryContainer, config=config)

    connection_management = providers.Singleton(
        ConnectionManager,
        repository=repository.local_user_machine_repository,
    )

    plugins = providers.Container(
        PluginContainer,
        config=config,
        connection_management=connection_management,
        ws_relay_session_repository=repository.ws_relay_session_repository,
        bot_qpm_repository=repository.bot_qpm_repository,
    )

    services = providers.Container(
        CoreServiceContainer,
        config=config,
        secret_plugin=plugins.secret_plugin,
        changeflow_plugin=plugins.changeflow_plugin,
        auth_plugin=plugins.auth_plugin,
        a2a_gateway_plugin=plugins.a2a_gateway_plugin,
        arca_sandbox_plugin_factory=plugins.arca_sandbox_plugin_factory,
        desktop_sandbox_plugin=plugins.desktop_sandbox_plugin,
        poolab_sandbox_plugin_factory=plugins.poolab_sandbox_plugin_factory,
        teclaw_bot_plugin_factory=plugins.teclaw_bot_plugin_factory,
        k8s_sandbox_plugin_factory=plugins.k8s_sandbox_plugin_factory,
        docker_sandbox_plugin=plugins.docker_sandbox_plugin,
        k8s_client_manager=plugins.k8s_client_manager,
        connection_management=connection_management,
        bot_repo=repository.bot_repository,
        device_repo=repository.device_repository,
        ac_bot_repo=repository.ac_bot_repository,
        ac_bot_publish_repo=repository.ac_bot_publish_repository,
        device_binding_repo=repository.device_binding_repository,
        api_gateway_repo=repository.api_gateway_repository,
        bot_device_rel_repo=repository.bot_device_rel_repository,
        bot_session_repo=repository.bot_session_repository,
        publish_repo=repository.publish_repository,
        publish_batch_repo=repository.publish_batch_repository,
        publish_record_repo=repository.publish_record_repository,
        tenant_repo=repository.tenant_repository,
        system_config_repo=repository.system_config_repository,
        device_template_repo=repository.device_template_repository,
        local_user_machine_repo=repository.local_user_machine_repository,
        bot_run_repository=repository.bot_run_repository,
        bot_run_queue_repository=repository.bot_run_queue_repository,
        bot_run_interaction_repository=repository.bot_run_interaction_repository,
        bot_run_queue_chunk_repository=repository.bot_run_queue_chunk_repository,
        bot_qpm_repository=repository.bot_qpm_repository,
        distributed_lock_repository=repository.distributed_lock_repository,
        cache_plugin=plugins.cache_plugin,
        file_transfer_backend=plugins.file_transfer_backend,
        session_file_url_projector=plugins.session_file_url_projector,
        oss_streaming_proxy=plugins.oss_streaming_proxy,
        ws_relay_session_repo=repository.ws_relay_session_repository,
        ticket_repository=repository.ticket_repository,
        session_ticket_repository=repository.session_ticket_repository,
        device_callback_handler=providers.Singleton(
            DeviceCallbackHandler,
            publish_service_factory=_lazy_publish_service,
        ),
        eval_consistency_check=plugins.eval_consistency_check,
        eval_session_log=plugins.eval_session_log,
        message_rate_limiter_plugin=plugins.message_rate_limiter_plugin,
        message_rate_limit_policy_plugin=plugins.message_rate_limit_policy_plugin,
    )

    tasks = providers.Container(
        CoreTaskContainer,
        config=config,
        distributed_lock_service=services.distributed_lock_service,
        distributed_lock_repository=repository.distributed_lock_repository,
        device_repo=repository.device_repository,
        device_binding_repo=repository.device_binding_repository,
        sandbox_device_router=services.sandbox_device_router,
        bot_run_queue_repository=repository.bot_run_queue_repository,
        ticket_repository=repository.ticket_repository,
        paas_service_facade=services.paas_facade,
        file_transfer_backend=services.file_transfer_backend,
        device_service=services.device_service,
        bot_manage_service=services.bot_management_service,
        bot_repo=repository.bot_repository,
        bot_device_rel_repo=repository.bot_device_rel_repository,
        arca_ttl_schedule_repository=repository.arca_ttl_schedule_repository,
        system_config_service=services.system_config_service,
        publish_service=services.publish_service,
        publish_record_repository=repository.publish_record_repository,
    )

    cron_lifecycle = providers.Singleton(
        CronLifecycle,
        app_scheduler=services.app_scheduler,
        tasks=providers.List(
            providers.Callable(
                _select_renewal_task,
                config.renewal_scheduler.engine,
                tasks.device_ttl_timer_task,
                tasks.deadline_renewal_task,
            ),
            tasks.bot_run_recovery_task,
            tasks.file_transfer_poller_task,
            tasks.expire_sandbox_timer_task,
            tasks.publish_retry_sweep_task,
        ),
    )

    a2a_gateway_config = providers.Singleton(
        A2aGatewayConfig,
        public_base_url=config.a2a.public_base_url,
    )
    a2a_gateway_route_registrar = providers.Singleton(
        A2aGatewayRouteRegistrar,
        config=a2a_gateway_config,
        plugin=plugins.a2a_gateway_plugin,
        run_dispatcher=services.a2a_run_dispatcher,
        task_engine=services.a2a_task_engine,
        secret_plugin=plugins.secret_plugin,
    )
    route_registrars = providers.List(
        a2a_gateway_route_registrar,
    )

    # ── Lifecycle-ordered component list ─────────────────────────────────────
    # Start order: DatabaseManager → ConnectionManager → InstanceRouter →
    #   WorkerRouter → CronLifecycle → BotRequestWorker → LocalProcessManager.
    # Stop order: reverse of above.
    lifecycle_components = providers.List(
        providers.Singleton(DatabaseManagerLifecycle),
        services.connection_management,
        services.instance_router,
        services.worker_router,
        cron_lifecycle,
        services.bot_request_worker,
        providers.Singleton(LocalProcessManagerLifecycle),
        providers.Singleton(
            AsyncCloseableLifecycle,
            resource=services.oss_streaming_proxy,
        ),
    )


def _resolve_all_providers(container: containers.DeclarativeContainer) -> None:
    """Recursively resolve all providers in a container tree.

    Walks all sub-containers and calls ``provider()`` on every
    Singleton / Factory / Selector to eagerly materialise them.
    ``Configuration`` and ``Dependency`` providers are skipped (calling
    them has no effect).
    """
    for name, provider in container.providers.items():
        if isinstance(provider, (providers.Configuration, providers.Dependency)):
            continue
        if isinstance(provider, providers.Container):
            sub = provider()
            _resolve_all_providers(sub)
            continue
        try:
            provider()
        except Exception as e:
            logger.error("  failed to resolve %s: %s", name, e)
            raise


async def initialize_services(container: containers.DeclarativeContainer) -> None:
    """Eagerly resolve all components and start lifecycle-aware services.

    Resolution order: plugins → repository → services → tasks.
    Then starts all ``Lifecycle`` components in the order defined by
    ``container.lifecycle_components`` (first is DatabaseManager which
    initialises the database engine).
    """
    logger.info("Wiring web routers")
    container.wire(packages=["secbaas.community.adapters.web"])

    _log_config_summary(container)
    _log_container_components(container)

    logger.info("Resolving container.plugins …")
    _resolve_all_providers(container.plugins())

    logger.info("Resolving container.repository …")
    _resolve_all_providers(container.repository())

    logger.info("Resolving container.services …")
    _resolve_all_providers(container.services())

    logger.info("Resolving container.tasks …")
    _resolve_all_providers(container.tasks())

    # ── Start lifecycle components in order ─────────────────────────────────
    # First component (DatabaseManagerLifecycle) initialises the database;
    # subsequent components start desktop infra, cron, worker, etc.
    components: list[Lifecycle] = list(container.lifecycle_components())
    for component in components:
        name = type(component).__name__
        try:
            await component.start()
            logger.info("%s started", name)
        except Exception as e:
            logger.error("%s start failed: %s", name, e)
            raise RuntimeError(f"Failed to start {name}") from e

    logger.info("All components initialised successfully")


async def shutdown_services(container: containers.DeclarativeContainer) -> None:
    """Gracefully shut down all lifecycle-aware services.

    Stops all ``Lifecycle`` components in reverse order of
    ``container.lifecycle_components``.  Each component's ``stop()`` is
    called even if a preceding component fails.
    """
    components: list[Lifecycle] = list(container.lifecycle_components())
    for component in reversed(components):
        name = type(component).__name__
        try:
            await component.stop()
            logger.info("%s stopped", name)
        except Exception as e:
            logger.error("%s stop failed: %s", name, e)

    logger.info("All components shut down")


def _log_config_summary(container: containers.DeclarativeContainer) -> None:
    """Log a summary of resolved config values at startup."""
    import json

    config_dict = container.config()
    if not config_dict:
        logger.info("Container config: <empty>")
        return
    formatted = json.dumps(config_dict, indent=2, default=str, ensure_ascii=False)
    logger.info("Container config:\n%s", formatted)


def _apply_enterprise_plugins(container: ApplicationContainer) -> None:
    """Inject enterprise plugin options and apply engine-driven overlays.

    Runs at instance level (not class level) so that only this container
    is affected.  Called after every container creation, before
    ``initialize_services`` resolves providers — never after.

    Part 1 — plugin injection: the ``plugin_registry`` path
    (``has_enterprise_plugins`` + ``inject_into_plugin_container``)
    serves ALL residual enterprise plugins (arca_sdk sandbox, ZDAS_ORM,
    real cache/secret/auth/file_transfer, poolab/teclaw).  It must stay;
    removing it broke enterprise DI with ``Selector has no "arca_sdk"
    provider`` (Pitfall 3).

    Part 2 — engine-switch device-service overlay (D-08'): when
    ``config.renewal_scheduler.engine == "deadline"``, ``device_service``
    is overridden with the schedule-aware wrapper (Singleton, five parent
    dependencies + schedule_repo, same parameter group as the former
    enterprise factory).  Under the legacy engine the native
    ``DefaultDeviceService`` runs and the cold table is never written.
    This is the ONLY config-driven switch point (Rule 14).
    """
    try:
        from secbaas.community.plugin_registry import (
            has_enterprise_plugins,
            inject_into_plugin_container,
        )

        if has_enterprise_plugins():
            inject_into_plugin_container(container)
    except ImportError:
        pass

    # Singleton, not Factory: every consumer baked with the device_service
    # provider reference (publish_service, router Provide chains) must
    # resolve the SAME wrapped instance. A Factory here would construct a
    # fresh wrapper per resolution call and break consumer identity.
    if container.config.renewal_scheduler.engine() == "deadline":
        container.services().override_providers(
            device_service=providers.Singleton(
                ArcaScheduleAwareDeviceService,
                schedule_repo=container.repository().arca_ttl_schedule_repository(),
                # WR-02: the wrapper's register lead window must follow the
                # same config-driven rule as the scheduler (half of the
                # arca TTL period), not a hardcoded 12h — otherwise a
                # reconfigured arca.default_ttl_minutes would diverge the
                # lifecycle writes from scheduler/discovery writes until
                # the next self-healing pass. Same int coercion as
                # _core_tasks (WR-03: no ArcaConfigSchema).
                default_ttl_minutes=providers.Callable(
                    lambda v: int(v) if v else 1440,
                    container.config.arca.default_ttl_minutes,
                ),
                paas_facade=container.services().paas_facade(),
                repository=container.repository().device_repository(),
                device_template_service=container.services().device_template_service(),
                secret_plugin=container.plugins().secret_plugin(),
                callback_handler=container.services().device_callback_handler(),
            )
        )
