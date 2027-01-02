"""Central DI container construction.

``build_injector`` is the single place where the module list lives. Each
per-business-module ``Module`` is added here as it migrates onto DI.

``eager_check_critical_bindings`` is a startup integrity check that
``adapters/http/boot.py`` runs when ``SERVER_ENV`` resolves to ``pre`` or
``prod``. It crashes loudly on boot if a critical binding is missing
instead of deferring the failure to first request. ``dev`` / local
boots skip it to keep startup snappy and to tolerate the prod-only
deps (ZDAS handle, Arca sandbox) that aren't reachable locally.
"""

from __future__ import annotations

from collections.abc import Iterable

from agentclaw.community.core.skill_center.canonical_center_store import (
    CanonicalCenterStoreConfig,
)
from agentclaw.community.core.skill_center.draft_content import DraftContentStoreConfig
from agentclaw.community.di.config import (
    DesktopSkillRecoveryConfig,
    HttpClientPoolConfig,
    McpRuntimeCredentialsConfig,
    TaskQueueConfig,
)
from agentclaw.community.di.modules.access_module import AccessModule
from agentclaw.community.di.modules.acli_clis_module import AcliClisModule
from agentclaw.community.di.modules.infrastructure.community.cli_center import (
    CommunityCliCenterModule,
)
from agentclaw.community.di.modules.agentswarm import AgentSwarmModule
from agentclaw.community.di.modules.aicoding_module import AICodingModule
from agentclaw.community.di.modules.apply_engine_module import (
    ApplyEngineModule,
)
from agentclaw.community.di.modules.bbs_config_module import BbsConfigModule
from agentclaw.community.di.modules.bbs_digest_module import BbsDigestModule
from agentclaw.community.di.modules.bot_app_grant_module import BotAppGrantModule
from agentclaw.community.di.modules.bot_chat_open_module import BotChatOpenModule
from agentclaw.community.di.modules.bot_collaborator_module import BotCollaboratorModule
from agentclaw.community.di.modules.bot_dormant_module import BotDormantModule
from agentclaw.community.di.modules.bot_extension_module import BotExtensionModule
from agentclaw.community.di.modules.bot_friend_auth_module import BotFriendAuthModule
from agentclaw.community.di.modules.bot_genome_module import BotGenomeModule
from agentclaw.community.di.modules.bot_copy_module import BotCopyModule
from agentclaw.community.di.modules.bot_inventory_module import BotInventoryModule
from agentclaw.community.di.modules.bot_knowledge_module import BotKnowledgeModule
from agentclaw.community.di.modules.bot_management_module import BotManagementModule
from agentclaw.community.di.modules.manifest_apply_module import ManifestApplyModule
from agentclaw.community.di.modules.managed_bots_module import ManagedBotsModule
from agentclaw.community.di.openapi_bot_operations_config import (
    OpenApiBotOperationsConfig,
)
from agentclaw.community.di.modules.evolution_catalog_module import EvolutionCatalogModule
from agentclaw.community.di.modules.bot_message_feedback_module import (
    BotMessageFeedbackModule,
)
from agentclaw.community.di.modules.bot_overview_module import BotOverviewModule
from agentclaw.community.di.modules.bot_public_module import BotPublicModule
from agentclaw.community.di.modules.bot_public_risk_module import BotPublicRiskModule
from agentclaw.community.di.modules.bot_quota_module import BotQuotaModule
from agentclaw.community.di.modules.caller_identity_module import CallerIdentityModule
from agentclaw.community.di.modules.channel_module import ChannelModule
from agentclaw.community.di.modules.common_config_module import CommonConfigModule
from agentclaw.community.di.modules.config_module import ConfigModule
from agentclaw.community.di.modules.content_store_module import ContentStoreModule
from agentclaw.community.di.modules.cron_module import CronModule
from agentclaw.community.di.modules.desktop_bot_module import DesktopBotModule
from agentclaw.community.di.modules.desktop_skill_recovery_config_module import (
    DesktopSkillRecoveryConfigModule,
)
from agentclaw.community.di.modules.devices_module import DevicesModule
from agentclaw.community.di.modules.digital_employee_module import DigitalEmployeeModule
from agentclaw.community.di.modules.economy_governance_module import (
    EconomyGovernanceModule,
)
from agentclaw.community.di.modules.engine_config_module import EngineConfigModule
from agentclaw.community.di.modules.engine_runtime_module import EngineRuntimeModule
from agentclaw.community.di.modules.engine_version_module import EngineVersionModule
from agentclaw.community.di.modules.execution_identity_module import (
    ExecutionIdentityModule,
)
from agentclaw.community.di.modules.expert_chat_module import ExpertChatModule
from agentclaw.community.di.modules.expert_market_module import ExpertMarketModule
from agentclaw.community.di.modules.grt_chat_module import GrtChatModule
from agentclaw.community.di.modules.harness_module import HarnessModule
from agentclaw.community.di.modules.http_client_module import HttpClientModule
from agentclaw.community.di.modules.identity_module import IdentityModule
from agentclaw.community.di.modules.installation_read_config_module import (
    InstallationReadConfigModule,
)
from agentclaw.community.di.modules.knowledge_management_module import (
    KnowledgeManagementModule,
)
from agentclaw.community.di.modules.manifest_fetch_module import ManifestFetchModule
from agentclaw.community.di.modules.mcp_module import McpModule
from agentclaw.community.di.modules.mcp_runtime_credentials_config_module import (
    McpRuntimeCredentialsConfigModule,
)
from agentclaw.community.di.modules.openapi_bot_access_check_config_module import (
    OpenApiBotAccessCheckConfigModule,
)
from agentclaw.community.di.modules.openapi_user_id_bypass_config_module import (
    OpenApiUserIdBypassConfigModule,
)
from agentclaw.community.di.modules.bot_manager_sync_module import (
    BotManagerSyncModule,
)
from agentclaw.community.di.bot_manager_sync_config import ManagerSyncConfig
from agentclaw.community.di.modules.bot_ownership_sync_module import (
    BotOwnershipSyncModule,
)
from agentclaw.community.di.modules.collaboration_repair_module import (
    CollaborationRepairModule,
)
from agentclaw.community.di.modules.owner_handoff_module import OwnerHandoffModule
from agentclaw.community.di.modules.quality_module import QualityModule
from agentclaw.community.di.modules.resources_module import ResourcesModule
from agentclaw.community.di.modules.runtime_projection_recovery_module import (
    RuntimeProjectionRecoveryModule,
)
from agentclaw.community.di.modules.service_bot_module import ServiceBotModule
from agentclaw.community.di.modules.session_resources_module import (
    SessionResourcesModule,
)
from agentclaw.community.di.modules.skill_center_group4_module import (
    SkillCenterGroup4Module,
)
from agentclaw.community.di.modules.skill_center_module import SkillCenterModule
from agentclaw.community.di.modules.skill_version_module import SkillVersionModule
from agentclaw.community.di.modules.skills_pool_module import SkillsPoolModule
from agentclaw.community.di.modules.space_knowledge_module import SpaceKnowledgeModule
from agentclaw.community.di.modules.spaces_module import SpacesModule
from agentclaw.community.di.modules.bot_pin_module import BotPinModule
from agentclaw.community.di.modules.system_config_module import SystemConfigModule
from agentclaw.community.di.modules.task_artifact_config_module import (
    TaskArtifactConfigModule,
)
from agentclaw.community.di.modules.task_discovery_module import TaskDiscoveryModule
from agentclaw.community.di.modules.task_module import TaskModule
from agentclaw.community.di.modules.openapi_bot_config_module import (
    OpenApiBotConfigModule,
)
from agentclaw.community.di.modules.task.product_bot_delivery import (
    ProductBotDeliveryModule,
)
from agentclaw.community.di.modules.task_config_module import TaskConfigModule
from agentclaw.community.di.modules.task_persistence_module import TaskPersistenceModule
from agentclaw.community.di.modules.task_queue_module import TaskQueueModule
from agentclaw.community.di.modules.task_trajectory_config_module import (
    TaskTrajectoryConfigModule,
)
from agentclaw.community.di.modules.clawweb_config_module import (
    ClawwebConfigModule,
)
from agentclaw.community.di.modules.tc_file_upload_integration_module import (
    TcFileUploadIntegrationModule,
)
from agentclaw.community.di.modules.user_list_module import UserListModule
from agentclaw.community.di.modules.work_orders_module import WorkOrdersModule
from agentclaw.community.di.openapi_bot_access_check_config import (
    OpenApiBotAccessCheckConfig,
)
from agentclaw.community.di.openapi_user_id_bypass_config import (
    OpenApiUserIdBypassConfig,
)
from agentclaw.community.di.profile import DeployProfile
from agentclaw.community.di.profile_modules import modules_for
from agentclaw.community.di.todo_config import (
    TodoSchedulerConfig,
    TodoStateSyncConfig,
    TodoProductInteractionRetryConfig,
    TodoGateFailureSchedulerConfig,
    TodoBotTeamReviewNotifySchedulerConfig,
    TodoProductCancellationSchedulerConfig,
)
from agentclaw.community.di.space_knowledge_capture_config import (
    SpaceKnowledgeCaptureConfig,
)
from agentclaw.community.di.bot_knowledge_lifecycle_config import (
    BotKnowledgeLifecycleConfig,
)
from agentclaw.community.log import get_logger
from injector import Injector, Module

logger = get_logger()

# Global injector instance, set by build_injector after construction.
# Used by get_app_injector() for service locator pattern in legacy code.
_app_injector: Injector | None = None


def get_app_injector() -> Injector:
    """Return the global application injector.

    Raises:
        RuntimeError: If the injector has not been initialized yet.
    """
    if _app_injector is None:
        raise RuntimeError(
            "DI injector not initialized. "
            "Ensure build_injector() has been called during app startup."
        )
    return _app_injector


def build_injector(
    *,
    profile: DeployProfile,
    extra_modules: Iterable[Module] | None = None,
) -> Injector:
    """Construct the application's ``Injector``.

    The **base list** holds profile-independent business modules plus shared
    default bindings such as ``AccessModule`` and ``HttpClientModule``. Exactly
    one profile-specific column from ``modules_for(profile)`` is installed
    afterward. That column supplies profile-owned infrastructure and may
    intentionally override selected base keys; Injector's last binding wins.

    ``profile`` (a ``DeployProfile``) is resolved once at the composition
    root from the mandatory ``DEPLOY_PROFILE`` switch. ``extra_modules``
    lets a caller (or test) install additional bindings on top — e.g. an
    intra-profile override or a per-test fake.
    """
    modules: list[Module] = [
        ConfigModule(),
        McpRuntimeCredentialsConfigModule(),
        DesktopSkillRecoveryConfigModule(),
        # Trajectory analysis config (REQ-9 决策 #10): read the
        # ``task_trajectory`` user_config block → TrajectoryAnalysisConfig
        # (bot_id + tc_bot timeout). Sits in its own module to keep
        # ConfigModule at zero headroom under the 1000-line cap.
        TaskTrajectoryConfigModule(),
        # Clawweb host config (the ``task_nav`` clone target): read the
        # ``clawweb`` user_config block → ClawwebConfig.base_url the
        # clawweb-qualified HttpClient binds. Own module for the same headroom
        # reason as TaskTrajectoryConfigModule (config_module at zero headroom).
        ClawwebConfigModule(),
        # Task-artifact OBJECT_FILE object-store config (task module's own
        # ``task_artifact_storage`` block). Own module for the same headroom
        # reason as TaskTrajectoryConfigModule.
        TaskArtifactConfigModule(),
        # Public-API ``user_id`` bypass list (``openapi`` user_config block).
        # Own module for the same headroom reason; its provider refuses a
        # malformed block anywhere and a non-empty list in pre/prod, and is
        # resolved unconditionally below so that refusal fails the boot.
        OpenApiUserIdBypassConfigModule(),
        # Transitional Bot access check allowlist (``openapi.bot_access_check``);
        # resolved eagerly below so a malformed block fails the boot.
        OpenApiBotAccessCheckConfigModule(),
        ManagedBotsModule(),
        InstallationReadConfigModule(),
        SkillCenterModule(),
        SkillCenterGroup4Module(),
        RuntimeProjectionRecoveryModule(),
        SkillVersionModule(),
        ServiceBotModule(),
        DesktopBotModule(),
        SystemConfigModule(),
        CommonConfigModule(),
        BotManagementModule(),
        ManifestApplyModule(),
        BotCopyModule(),
        ExecutionIdentityModule(),
        OwnerHandoffModule(),
        DigitalEmployeeModule(),
        AgentSwarmModule(),
        BotQuotaModule(),
        BotExtensionModule(),
        ManifestFetchModule(),
        # The content store binds after the module that parses its blob root
        # (cfg.BotConfigManifestConfig) and before its two consumers.
        ContentStoreModule(),
        ApplyEngineModule(),
        BotGenomeModule(),
        BotInventoryModule(),
        SkillsPoolModule(),
        BotPublicModule(),
        BotOverviewModule(),
        BotPublicRiskModule(),
        ExpertMarketModule(),
        OpenApiBotConfigModule(),
        ProductBotDeliveryModule(
            use_secret_names=profile
            in {DeployProfile.CORP, DeployProfile.CORP_TEST, DeployProfile.LOCAL_K8S},
        ),
        TaskModule(),
        TaskConfigModule(),
        DevicesModule(),
        McpModule(),
        BotMessageFeedbackModule(),
        EvolutionCatalogModule(),
        AICodingModule(),
        CronModule(),
        EngineRuntimeModule(),
        ExpertChatModule(),
        GrtChatModule(),
        IdentityModule(),
        EngineConfigModule(),
        EngineVersionModule(),
        ChannelModule(),
        AccessModule(),
        ResourcesModule(),
        SessionResourcesModule(),
        TcFileUploadIntegrationModule(local=profile is not DeployProfile.CORP),
        SpacesModule(),
        BotPinModule(),
        BotKnowledgeModule(profile),
        KnowledgeManagementModule(profile),
        SpaceKnowledgeModule(),
        WorkOrdersModule(),
        BotFriendAuthModule(),
        HarnessModule(),
        BotCollaboratorModule(),
        # Backend→BCS manager sync (default off): a strict config parse,
        # a stack of (un)available plugins, the bounded dispatcher and
        # its loop-owning lifecycle. Disabled binds zero resources.
        BotManagerSyncModule(),
        BotOwnershipSyncModule(),
        # Request-scoped collaboration repair (same default-off config block):
        # a factory that refuses before any write and builds its delivery
        # plugins on each request's own loop. Disabled binds zero resources.
        CollaborationRepairModule(),
        BotAppGrantModule(),
        BotChatOpenModule(),
        CallerIdentityModule(),
        AcliClisModule(),
        CommunityCliCenterModule(),  # Configured fallback; profile modules can override it.
        UserListModule(),
        BotDormantModule(),
        TaskQueueModule(),
        TaskPersistenceModule(),
        QualityModule(),
        # HTTP transport (real httpx) — shared by every base profile. Only the
        # test/corp_test columns override these keys with LocalHttpClient;
        # singlebox intentionally uses the real clients for local services.
        HttpClientModule(),
        EconomyGovernanceModule(),
        TaskDiscoveryModule(),
        BbsConfigModule(),
        BbsDigestModule(),
    ]

    modules.extend(modules_for(profile))

    if extra_modules:
        modules.extend(extra_modules)
    global _app_injector
    _app_injector = Injector(modules)

    # Validate the outbound HTTP transport config on EVERY profile, not just
    # the pre/prod eager check below.
    #
    # `http_client` rejects unknown keys by raising, and that raise has to land
    # somewhere that stops a boot. `eager_check_critical_bindings` only runs on
    # pre/prod (adapters/http/boot.py), and on a dev / singlebox / community boot
    # the raise would instead surface inside `discover_lifecycle_participants`,
    # which swallows provider exceptions — so the app would start with no real
    # HttpClient bindings at all and defer the failure to the first outbound
    # request. Resolving here makes an invalid block fail the same way in every
    # column. It is a pure dict read with no I/O, so it costs nothing when the
    # config is valid, which is the only case that reaches production.
    _app_injector.get(HttpClientPoolConfig)

    # Same reasoning for the task-queue owner: `task_queue` rejects an `app_name`
    # the column cannot hold faithfully by raising, and a raise that only
    # surfaced inside `discover_lifecycle_participants` would silently drop the
    # TaskWorker binding — an app that boots clean and never runs a queued task.
    # Resolving it here makes a bad owner name fail the boot on every profile.
    from agentclaw.community.core.bot_management.owner_handoff.contracts import (
        OwnerHandoffPolicy,
    )

    _app_injector.get(OwnerHandoffPolicy)
    _app_injector.get(TaskQueueConfig)
    # Todo scheduler config is strict; resolve it outside lifecycle discovery,
    # whose compatibility behavior intentionally skips raising providers.
    _app_injector.get(TodoSchedulerConfig)
    _app_injector.get(TodoStateSyncConfig)
    _app_injector.get(TodoProductInteractionRetryConfig)
    _app_injector.get(TodoGateFailureSchedulerConfig)
    _app_injector.get(TodoProductCancellationSchedulerConfig)
    _app_injector.get(TodoBotTeamReviewNotifySchedulerConfig)
    _app_injector.get(SpaceKnowledgeCaptureConfig)
    # Validate before lifecycle discovery can swallow a raising provider.
    _app_injector.get(BotKnowledgeLifecycleConfig)
    _app_injector.get(CanonicalCenterStoreConfig)
    _app_injector.get(DraftContentStoreConfig)
    _app_injector.get(DesktopSkillRecoveryConfig)
    _app_injector.get(McpRuntimeCredentialsConfig)
    # The public-API ``user_id`` bypass list is the same shape of risk with a
    # sharper edge: its provider refuses a malformed block, and a non-empty
    # list in pre/prod. Left lazy, that refusal would be swallowed here on a
    # dev / singlebox / community boot and come back as a 500 on the first
    # user-scoped /openapi/v1 request (``resolve_user_id_bypass`` does not
    # read a raising provider as "no bypass"). Resolving it here makes the
    # refusal a failed boot on every profile, pre/prod included.
    _app_injector.get(OpenApiUserIdBypassConfig)
    _app_injector.get(OpenApiBotAccessCheckConfig)
    _app_injector.get(OpenApiBotOperationsConfig)
    # Manager-sync config: the strict parser refuses an unknown key, a
    # mistyped value, or an enabled block with missing fields — and that
    # refusal must be a failed boot on every profile (a disabled block is
    # the default and resolves cleanly, so this costs one dict read).
    _app_injector.get(ManagerSyncConfig)

    return _app_injector


# ── Eager bootstrap check ───────────────────────────────────────────────


def eager_check_critical_bindings(injector: Injector) -> None:
    """Resolve a small allowlist of critical bindings to surface
    misconfiguration at startup rather than first request.

    The list is intentionally short — only bindings whose absence
    breaks the app's core operations (auth, database, the typed
    configs that downstream services derive from). Resolving them
    here forces their providers to run; any unbound dep raises
    ``UnsatisfiedRequirement`` immediately.

    Call site: ``finalize_worker_runtime`` (``adapters/http/boot.py``) runs
    this when ``SERVER_ENV`` resolves to ``pre`` or ``prod``. ``dev`` / local boots skip it because
    some prod-only deps (e.g. the ZDAS handle + the corp-registered critical
    config bindings) aren't expected to resolve cleanly under SQLite.
    """
    from agentclaw.community.api.bot_chat_service import OpenBotChatServiceProtocol
    from agentclaw.community.di.modules_bootstrap import get_eager_check_keys
    from agentclaw.community.plugin_api.auth import AuthPlugin
    from agentclaw.community.plugin_api.database import DatabasePlugin

    # Neutral critical bindings + any corp-only ones the corp composition root
    # registered (BuserviceSsoConfig / ArcaSandboxConfig). container.py names no
    # corp config type — the corp keys come through the registry (B8, pt 2).
    critical: list[type] = [
        DatabasePlugin,
        AuthPlugin,
        OpenBotChatServiceProtocol,
        # Kept for parity with the rest of this allowlist; `build_injector`
        # already resolves this on every profile, which is what actually makes
        # an invalid `http_client` block fail at startup (ci.enforce.md §E)
        # rather than at the first outbound call. This entry only ensures the
        # pre/prod aggregate names it alongside the other critical bindings.
        HttpClientPoolConfig,
        *get_eager_check_keys(),
    ]

    missing: list[str] = []
    for key in critical:
        try:
            injector.get(key)
        except Exception as exc:  # noqa: BLE001 — bubble up via aggregate
            missing.append(f"{key.__module__}.{key.__name__}: {exc}")

    if missing:
        raise RuntimeError(
            "DI eager-check failed: the following critical bindings did "
            "not resolve. Fix the bindings before deploying.\n  " + "\n  ".join(missing)
        )
    logger.info("[DI] eager-check OK: resolved %s critical bindings", len(critical))
