"""AicodingModule — production singletons for the aicoding module.

Replaces the lazy module-global ``_service`` in
``core/aicoding/dependencies/workspace.py`` with an injector
``@singleton`` binding. ``WorkspaceService`` has ``@inject`` on its
constructor and pulls ``BotService`` + ``DeviceService`` straight
from the injector — no module-specific construction logic, so a
``configure(binder)`` self-binding is enough.
"""

from __future__ import annotations


from agentclaw.community.api.aicoding.architect_rebind_service import (
    ArchitectRebindServiceProtocol,
)
from agentclaw.community.api.common_config_service import CommonConfigServiceProtocol
from agentclaw.community.api.data_proxy_service import DataProxyServiceProtocol
from agentclaw.community.api.workitem_service import WorkItemServiceProtocol
from agentclaw.community.api.workspace_service import WorkspaceServiceProtocol
from agentclaw.community.core.aicoding.protocols import (
    AicodingBotResolutionServiceProtocol,
    AicodingHostedWorkspaceServiceProtocol,
)
from agentclaw.community.core.aicoding.services.architect_rebind_service import (
    ArchitectRebindService,
)
from agentclaw.community.core.aicoding.services.bot_resolution_service import (
    AicodingBotResolutionService,
)
from agentclaw.community.core.aicoding.services.data_proxy_service import (
    DataProxyService,
)
from agentclaw.community.core.aicoding.services.hosted_workspace_service import (
    AicodingHostedWorkspaceService,
)
from agentclaw.community.core.aicoding.services.workspace_hosting_workitem_service import (
    WorkspaceHostingWorkItemService,
)
from agentclaw.community.core.aicoding.services.workspace_service import (
    WorkspaceService,
)
from agentclaw.community.core.bot_management.engines.aicoding.recycle_runtime import ArcaRecycleTransport
from agentclaw.community.core.bot_management.engines.registry import (
    configure_restart_common_config,
)
from agentclaw.community.core.bot_management.services.aicoding.workspace_hosting_service import (
    WorkspaceHostingService,
)
from agentclaw.community.core.bot_management.services.template_service import (
    TemplateService,
)
from agentclaw.community.core.aicoding.work_item_bots import (
    RepositoryWorkItemsBotLister,
    WorkItemsBotLister,
)
from agentclaw.community.core.aicoding.services.work_items_service import (
    AICodingWorkItemsService,
    WorkItemsProcessInflightLimiter,
)
from agentclaw.community.core.aicoding.work_items_service_protocol import (
    AICodingWorkItemsServiceProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository,
)
from injector import (
    Binder,
    CallError,
    Injector,
    Module,
    UnsatisfiedRequirement,
    inject,
    provider,
    singleton,
)


class AICodingModule(Module):
    """Production bindings for the ai coding module.

    NOTE: ``WorkflowCatalogService`` reads corp ``AntCodeConfig`` — its binding
    lives in the corp-only ``CorpAICodingModule`` (corp + test columns), not here,
    so this base module (shipped to community) references no corp config (B8 review).
    """

    def configure(self, binder: Binder) -> None:
        binder.bind(WorkspaceService, to=WorkspaceService, scope=singleton)
        binder.bind(
            AicodingBotResolutionService,
            to=AicodingBotResolutionService,
            scope=singleton,
        )
        binder.bind(
            AicodingBotResolutionServiceProtocol,
            to=AicodingBotResolutionService,
            scope=singleton,
        )
        binder.bind(DataProxyService, to=DataProxyService, scope=singleton)
        binder.bind(
            WorkspaceHostingWorkItemService,
            to=WorkspaceHostingWorkItemService,
            scope=singleton,
        )
        binder.bind(ArchitectRebindService, to=ArchitectRebindService, scope=singleton)
        binder.bind(
            WorkItemsBotLister,
            to=RepositoryWorkItemsBotLister,
            scope=singleton,
        )
        binder.bind(
            WorkItemsProcessInflightLimiter,
            to=WorkItemsProcessInflightLimiter,
            scope=singleton,
        )
        binder.bind(
            AICodingWorkItemsService, to=AICodingWorkItemsService, scope=singleton
        )
        # Resolve only when a coding restart reads its switch, after all module
        # overrides are installed. Capturing this injector avoids a service locator.
        injector = binder.injector
        configure_restart_common_config(
            lambda: injector.get(CommonConfigServiceProtocol)
        )

    @singleton
    @provider
    @inject
    def _work_items_service_protocol(
        self, svc: AICodingWorkItemsService
    ) -> AICodingWorkItemsServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _workspace_service_protocol(
        self, svc: WorkspaceService
    ) -> WorkspaceServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _data_proxy_service_protocol(
        self, svc: DataProxyService
    ) -> DataProxyServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _workitem_service_protocol(
        self, svc: WorkspaceHostingWorkItemService
    ) -> WorkItemServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _architect_rebind_service_protocol(
        self, svc: ArchitectRebindService
    ) -> ArchitectRebindServiceProtocol:
        return svc

    @singleton
    @provider
    @inject
    def _hosted_workspace_service(
        self,
        bot_repo: BotRepository,
        template_service: TemplateService,
        injector: Injector,
    ) -> AicodingHostedWorkspaceService:
        # 托管工作空间（workspace hosting）是 corp 才安装的依赖：社区列为构造期未提供，
        # 解析失败返回 None，由服务自身的 ``_require_workspace_hosting`` 守卫报错（B8）。
        try:
            workspace_hosting_service = injector.get(WorkspaceHostingService)
        except (UnsatisfiedRequirement, CallError):
            workspace_hosting_service = None
        return AicodingHostedWorkspaceService(
            bot_repo=bot_repo,
            template_service=template_service,
            workspace_hosting_service=workspace_hosting_service,
        )

    @singleton
    @provider
    def _hosted_workspace_service_protocol(
        self, svc: AicodingHostedWorkspaceService
    ) -> AicodingHostedWorkspaceServiceProtocol:
        return svc

    @singleton
    @provider
    def arca_recycle_transport(self) -> ArcaRecycleTransport:
        return ArcaRecycleTransport()
