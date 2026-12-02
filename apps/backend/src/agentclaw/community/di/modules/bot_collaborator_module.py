"""BotCollaboratorModule — production bindings for the bot_collaborator module.

Bindings:

- ``CollaboratorRepositoryProtocol`` — binds to the unified ``CollaboratorRepository``
  which uses ``DatabasePlugin.orm_session()`` and works for both SQLite and ZDAS.
- ``BotCollabLogRepositoryProtocol`` — binds to ``BotCollabLogRepository``.
- ``BotCollabLockRepositoryProtocol`` — binds to ``BotCollabLockRepository``.
- ``CollaboratorService`` — plain class, providers wire it up.
- ``CollaboratorLockService`` — plain class, providers wire it up.

Tests construct services directly with mocks (no fake services); the
bindings exist so production routes can use ``Injected(...)``.
"""

from __future__ import annotations

from agentclaw.community.core.bot_management.addressing import BotAddressResolverProtocol
from agentclaw.community.core.bot_management.services.accs_registry_service import (
    AccsBotRegistryService,
)
from injector import Binder, Injector, Module, inject, provider, singleton

from agentclaw.community.api.collaborator_lock_service import (
    CollaboratorLockServiceProtocol,
)
from agentclaw.community.api.bot_manager_sync import BotManagerSyncProtocol
from agentclaw.community.api.collaborator_service import CollaboratorServiceProtocol
from agentclaw.community.api.member_management_capability import (
    MemberManagementCapabilityProtocol,
)
from agentclaw.community.core.bot_collaborator.protocols import (
    BotServiceProtocol,
    CollaboratorServiceProtocol as CoreCollaboratorServiceProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (
    CollaboratorRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotCollabLogRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotCollabLockRepositoryProtocol,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_service import (
    CollaboratorService,
)
from agentclaw.community.core.bot_collaborator.services.credentials_admins_writer import (
    DeviceCredentialsAdminsWriter,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.bot_collaborator.services.aicoding.member_management_capability import (
    AICodingMemberManagementCapability,
)
from agentclaw.community.core.bot_collaborator.services.member_management_capability import (
    MemberManagementCapabilityService,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_lock_service import (
    CollaboratorLockService,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_management.services.template_service import (
    TemplateService,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.di.modules.skill_center_module import (
    DeviceFilesystemDispatcher,
)
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.core.repository.implementations.bot.collaborator import (
    CollaboratorRepository,
)
from agentclaw.community.core.repository.implementations.bot.collab_log import (
    BotCollabLogRepository,
)
from agentclaw.community.core.repository.implementations.bot.collab_lock import (
    BotCollabLockRepository,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol


class BotCollaboratorModule(Module):
    """Bindings for bot_collaborator - unified repository works for both SQLite and ZDAS."""

    def configure(self, binder: Binder) -> None:
        # Bind the unified repository implementations
        binder.bind(
            CollaboratorRepositoryProtocol,
            to=CollaboratorRepository,
            scope=singleton,
        )
        binder.bind(
            BotCollabLogRepositoryProtocol,
            to=BotCollabLogRepository,
            scope=singleton,
        )
        binder.bind(
            BotCollabLockRepositoryProtocol,
            to=BotCollabLockRepository,
            scope=singleton,
        )

    @singleton
    @provider
    @inject
    def collaborator_lock_service(
        self,
        lock_repo: BotCollabLockRepositoryProtocol,
        collab_service: CoreCollaboratorServiceProtocol,
        bot_service: BotServiceProtocol,
        bot_addresses: BotAddressResolverProtocol,
    ) -> CollaboratorLockService:
        """Construct ``CollaboratorLockService``."""
        return CollaboratorLockService(
            lock_repo=lock_repo,
            collab_service=collab_service,
            bot_service=bot_service,
            bot_addresses=bot_addresses,
        )

    @singleton
    @provider
    @inject
    def member_management_capability_service(
        self,
        template_service: TemplateService,
    ) -> MemberManagementCapabilityService:
        """Construct engine-agnostic member-management capability coordinator."""
        return MemberManagementCapabilityService(
            engine_capabilities=(AICodingMemberManagementCapability(template_service),),
        )

    @singleton
    @provider
    @inject
    def credentials_admins_writer(
        self,
        collaborator_repo: CollaboratorRepositoryProtocol,
        bot_publish_repo: BotPublishRepositoryProtocol,
        injector: Injector,
    ) -> DeviceCredentialsAdminsWriter:
        """Construct ``DeviceCredentialsAdminsWriter``.

        ``resolver`` / ``device_fs_dispatcher`` 走 lazy ``Callable`` thunk 注入,打断
        构造期 DI 循环(device 图反向依赖 ``BotService``);collaborator_repo /
        bot_publish_repo 直接注入(均为 singleton repository)。被 ``CollaboratorService``
        (运行时协作者变更同步) 和 ``TeclawPublishTaskHandler`` (发布后 seed) 共用。
        """
        return DeviceCredentialsAdminsWriter(
            collaborator_repo=collaborator_repo,
            bot_publish_repo=bot_publish_repo,
            resolver_provider=lambda: injector.get(DeviceContextResolver),
            device_fs_dispatcher_provider=lambda: injector.get(
                DeviceFilesystemDispatcher
            ),
        )

    @singleton
    @provider
    @inject
    def collaborator_service(
        self,
        collaborator_repo: CollaboratorRepositoryProtocol,
        bot_repo: BotRepository,
        passport_plugin: PassportPlugin,
        credentials_admins_writer: DeviceCredentialsAdminsWriter,
        space_access_service: SpaceAccessServiceProtocol,
        manager_sync: BotManagerSyncProtocol,
        accs_registry: AccsBotRegistryService,
        member_management_capability_service: MemberManagementCapabilityService,
    ) -> CollaboratorService:
        """Construct ``CollaboratorService``.

        ``.credentials`` 的 ADMINS= 同步委托给 ``DeviceCredentialsAdminsWriter`` (对
        service bot 解析在线 binding、对其它 bot 回退 resolve_for_bot)。设备解析/读写
        的 DI 循环由 writer 内部的 lazy thunk 打断。

        ``manager_sync`` 是必填的 BCS 管理集同步旁路
        (``BotManagerSyncProtocol``)：feature 关闭或栈不可用时由
        ``BotManagerSyncModule`` 绑定 ``DisabledBotManagerSync``（零资源），
        协作变更回调把同步请求只送进这个入口、失败不上抛。

        ``accs_registry`` 是 OCB → accs 的 S2S 客户端：协作者授权的全量
        收敛推送同样只发生在提交成功后的回调里，未配置 accs 时服务层
        自身跳过（与 manager_sync 的 best-effort 视角一致）。
        """
        return CollaboratorService(
            collaborator_repo=collaborator_repo,
            bot_repo=bot_repo,
            passport_plugin=passport_plugin,
            credentials_admins_writer=credentials_admins_writer,
            space_access_service=space_access_service,
            manager_sync=manager_sync,
            accs_registry=accs_registry,
            member_management_capability_service=member_management_capability_service,
        )

    # ── Core Protocol aliases (for core layer internal use) ───────────────

    @singleton
    @provider
    @inject
    def _core_collaborator_service_protocol(
        self, svc: CollaboratorService
    ) -> CoreCollaboratorServiceProtocol:
        """Bind core layer's CollaboratorServiceProtocol."""
        return svc

    # ── Service API Protocol aliases (for api/layer use) ────────────────

    @singleton
    @provider
    @inject
    def _collaborator_service_protocol(
        self, svc: CollaboratorService
    ) -> CollaboratorServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _collaborator_lock_service_protocol(
        self, svc: CollaboratorLockService
    ) -> CollaboratorLockServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _member_management_capability_protocol(
        self, svc: MemberManagementCapabilityService
    ) -> MemberManagementCapabilityProtocol:
        return svc
