"""TaskPersistenceModule — binds the 5 task repository protocols to their ORM
implementations as singletons.

Profile-independent: the only per-profile difference is the ``DatabasePlugin``
injected into each constructor, which is bound one layer below by the profile's
infrastructure module (CommunityDatabase / SqliteDB / corp ZdasDB). Mirrors
``TaskQueueModule``.

The trajectory read-side ``TaskTrajectoryAssembler`` (REQ-8, P4) is bound here
too — it consumes ONLY ``TaskTrajectoryRepositoryProtocol`` (bound just above),
is a lightweight DI constructable service-layer object, and co-locating the
binding with the trajectory repo keeps the trajectory read-side wiring in one
place so P5's analysis service can ``Injected(...)`` it (per the P4 task's
"lean toward DI registration" guidance).

The trajectory analysis side ``TaskTrajectoryAnalyzer`` (REQ-9, P5a) is bound
here too — it consumes the bot-caller ``OpenApiBotPort`` (optional; resolved like
task_module resolves it, with try/except → None in lightweight DI injectors
that don't bind the port) + ``TrajectoryAnalysisConfig`` (from ConfigModule;
fall back to the in-process default when unbound). Co-located with the
assembler so the trajectory read + analysis wiring stays in one place.
"""

import logging

from injector import Binder, Injector, Module, provider, singleton

from agentclaw.community.core.repository.implementations.task.task_action_log_repository import (
    TaskActionLogRepository,
)
from agentclaw.community.core.repository.implementations.task.task_artifact_repository import (
    TaskArtifactRepository,
)
from agentclaw.community.core.repository.implementations.task.task_callback_correlation_repository import (
    TaskCallbackCorrelationRepository,
)
from agentclaw.community.core.repository.implementations.task.task_callback_repository import (
    TaskCallbackRepository,
)
from agentclaw.community.core.repository.implementations.task.task_graph_repository import (
    TaskGraphRepository,
)
from agentclaw.community.core.repository.implementations.task.task_info_repository import (
    TaskInfoRepository,
)
from agentclaw.community.core.repository.implementations.task.task_node_relation_repository import (
    TaskNodeRelationRepository,
)
from agentclaw.community.core.repository.implementations.task.task_node_repository import (
    TaskNodeRepository,
)
from agentclaw.community.core.repository.implementations.task.task_node_run_info_repository import (
    TaskNodeRunInfoRepository,
)
from agentclaw.community.core.repository.implementations.task.task_trajectory_repository import (
    TaskTrajectoryRepository,
)
from agentclaw.community.core.repository.protocols.task import (
    TaskActionLogRepositoryProtocol,
    TaskArtifactRepositoryProtocol,
    TaskCallbackCorrelationRepositoryProtocol,
    TaskCallbackRepositoryProtocol,
    TaskGraphRepositoryProtocol,
    TaskInfoRepositoryProtocol,
    TaskNodeRelationRepositoryProtocol,
    TaskNodeRepositoryProtocol,
    TaskNodeRunInfoRepositoryProtocol,
    TaskTrajectoryRepositoryProtocol,
)
from agentclaw.community.core.task.task_context.task_trajectory.assembler import (
    TaskTrajectoryAssembler,
)
from agentclaw.community.core.task.task_context.task_trajectory.analyzer import (
    TaskTrajectoryAnalyzer,
)
from agentclaw.community.core.task.task_context.task_trajectory.trajectory_service import (
    TaskTrajectoryService,
    TaskTrajectoryServiceProtocol,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_api_service import (
    TaskArtifactApiService,
    TaskArtifactApiServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectFileService,
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_file_service import (
    TaskArtifactObjectFileService,
    TaskArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.task_context.task_context_service import (
    TaskContextService,
)
from agentclaw.community.core.task.task_context.task_graph_service import (
    TaskGraphService,
)
from agentclaw.community.core.task.repository.task_intake_repository import (
    TaskIntakeRepository,
    TaskIntakeRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.records import (
    ContextCollabRepositoryProtocol as L4ContextCollabRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.repository import (
    ContextCollabRepository as L4ContextCollabRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_reader import (
    ProductProfileReader,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.records import (
    ContextStatusRecord,
    ProductRecordDecoder,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.repository import (
    ContextCollabRepository,
    ContextCollabRepositoryProtocol,
)
from agentclaw.community.core.task.task_runner.client.bcs_bot_token_provider import (
    BcsBotTokenProvider,
)
from agentclaw.community.core.task.task_runner.client.bcs_token_provider import (
    BcsTokenProvider,
)
from agentclaw.community.core.task.task_runner.client.session_files.bcs_session_files_client import (
    BcsSessionFilesClient,
)
from agentclaw.community.core.task.task_runner.client.ports import (
    BcsClientPort,
    OpenApiBotPort,
)
from agentclaw.community.api.task.task_context_service import TaskContextServiceProtocol
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage_config import (
    TaskArtifactStorageConfig,
)
from agentclaw.community.di.task_trajectory_config import TrajectoryAnalysisConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage import (
    TaskArtifactObjectStoragePlugin,
)

logger = logging.getLogger("task.persistence")


class TaskPersistenceModule(Module):
    """Bind the 5 task repository contracts to their unified ORM implementations."""

    @singleton
    @provider
    def l4_context_collab_repository(
        self,
        db: DatabasePlugin,
        catalog: ProductProfileReader,
    ) -> L4ContextCollabRepositoryProtocol[ContextStatusRecord]:
        # L4 owns SQL and only sees a lower read contract. L6 decodes optional
        # product metadata from that same read; creation never invokes it.
        return L4ContextCollabRepository(db, ProductRecordDecoder(catalog))

    def configure(self, binder: Binder) -> None:
        binder.bind(
            TaskIntakeRepositoryProtocol, to=TaskIntakeRepository, scope=singleton
        )
        # L6 product storage is separate from the L4 primitive provider above.
        # Both delegate Collet/Task/Event SQL to the same canonical L4 models.
        binder.bind(
            ContextCollabRepositoryProtocol,
            to=ContextCollabRepository,
            scope=singleton,
        )
        binder.bind(
            TaskActionLogRepositoryProtocol, to=TaskActionLogRepository, scope=singleton
        )
        binder.bind(
            TaskGraphRepositoryProtocol, to=TaskGraphRepository, scope=singleton
        )
        binder.bind(TaskInfoRepositoryProtocol, to=TaskInfoRepository, scope=singleton)
        binder.bind(TaskNodeRepositoryProtocol, to=TaskNodeRepository, scope=singleton)
        binder.bind(
            TaskNodeRunInfoRepositoryProtocol,
            to=TaskNodeRunInfoRepository,
            scope=singleton,
        )
        binder.bind(
            TaskNodeRelationRepositoryProtocol,
            to=TaskNodeRelationRepository,
            scope=singleton,
        )
        binder.bind(
            TaskCallbackRepositoryProtocol,
            to=TaskCallbackRepository,
            scope=singleton,
        )
        binder.bind(
            TaskTrajectoryRepositoryProtocol,
            to=TaskTrajectoryRepository,
            scope=singleton,
        )
        # Trajectory read-side assembler (REQ-8, P4): consumes the trajectory
        # repo (TaskTrajectoryRepositoryProtocol → TaskTrajectoryRepository
        # above); light DI-constructable service-layer object. Bound alongside
        # the trajectory repo so P5's analysis service can Injected(...) it.
        binder.bind(
            TaskTrajectoryAssembler, to=TaskTrajectoryAssembler, scope=singleton
        )
        binder.bind(
            TaskCallbackCorrelationRepositoryProtocol,
            to=TaskCallbackCorrelationRepository,
            scope=singleton,
        )
        # Artifact manifest read side (spec 2026-10-20-task-artifact-domain):
        # rows are written inline in the save_graph transaction; this binding
        # serves the read queries (dashboard enrichment / trajectory HTML) and
        # the manual-registration API write (`TaskArtifactApiService` below).
        binder.bind(
            TaskArtifactRepositoryProtocol,
            to=TaskArtifactRepository,
            scope=singleton,
        )
        # Artifact API service is built by ``task_artifact_api_service`` below:
        # required graph/artifact repositories plus optional configured BCS
        # session-file collaborators all meet in this composition root.

    @singleton
    @provider
    def task_artifact_api_service(
        self, injector: Injector
    ) -> TaskArtifactApiServiceProtocol:
        """Construct artifact registration + dashboard session-file reconciliation.

        The manifest repositories are required. BCS HMAC/session-token providers are
        optional so lightweight test/local injectors preserve the historical DB-only
        artifact behavior. Empty BCS credentials disable discovery rather than
        constructing a client that can only fail every dashboard request.
        """
        graph_repo = injector.get(TaskGraphRepositoryProtocol)
        artifact_repo = injector.get(TaskArtifactRepositoryProtocol)
        task_info_repo = injector.get(TaskInfoRepositoryProtocol)

        session_files = None
        try:
            bcs_token = injector.get(BcsTokenProvider)
            configured = all(
                str(getattr(bcs_token, name, "") or "").strip()
                for name in ("base_url", "token", "secret")
            )
            if configured:
                session_files = BcsSessionFilesClient(bcs_token)
            else:
                logger.info(
                    "[task-persistence] BCS session-file client disabled: "
                    "base_url/token/secret not fully configured"
                )
        except Exception as exc:  # noqa: BLE001 optional integration is unbound
            logger.info(
                "[task-persistence] BcsTokenProvider 未绑定 → session-file 同步关闭:%s: %s",
                type(exc).__name__,
                exc,
            )

        try:
            bcs_bot_tokens = injector.get(BcsBotTokenProvider)
        except Exception as exc:  # noqa: BLE001 optional caller identity is unbound
            logger.info(
                "[task-persistence] BcsBotTokenProvider 未绑定 → session-file 使用 HMAC-only:%s: %s",
                type(exc).__name__,
                exc,
            )
            bcs_bot_tokens = None

        return TaskArtifactApiService(
            graph_repo=graph_repo,
            artifact_repo=artifact_repo,
            session_files=session_files,
            bcs_bot_tokens=bcs_bot_tokens,
            task_info_repo=task_info_repo,
        )

    @singleton
    @provider
    def task_artifact_object_file_service(
        self, injector: Injector
    ) -> TaskArtifactObjectFileServiceProtocol:
        """Construct the OBJECT_FILE upload/download proxy service.

        The artifact object-store plugin is optional (try/except → None) so
        lightweight test/local injectors stay constructible — an unbound store
        surfaces per-request as ``TaskArtifactStorageNotConfiguredError``
        (503), matching the analyzer's optional-port posture above.
        """
        graph_repo = injector.get(TaskGraphRepositoryProtocol)
        artifact_repo = injector.get(TaskArtifactRepositoryProtocol)
        config = injector.get(TaskArtifactStorageConfig)

        object_storage: TaskArtifactObjectStoragePlugin | None = None
        try:
            object_storage = injector.get(TaskArtifactObjectStoragePlugin)
        except Exception as exc:  # noqa: BLE001 optional seam is unbound
            logger.info(
                "[task-persistence] TaskArtifactObjectStoragePlugin 未绑定 → "
                "OBJECT_FILE 上传/下载将 503:%s: %s",
                type(exc).__name__,
                exc,
            )

        return TaskArtifactObjectFileService(
            graph_repo=graph_repo,
            artifact_repo=artifact_repo,
            object_storage=object_storage,
            config=config,
        )

    @singleton
    @provider
    def context_collab_artifact_object_file_service(
        self, injector: Injector
    ) -> ContextCollabArtifactObjectFileServiceProtocol:
        """Stage-scoped storage shares the object store, not legacy graph auth."""
        artifact_repo = injector.get(TaskArtifactRepositoryProtocol)
        config = injector.get(TaskArtifactStorageConfig)
        object_storage: TaskArtifactObjectStoragePlugin | None = None
        try:
            object_storage = injector.get(TaskArtifactObjectStoragePlugin)
        except Exception as exc:  # noqa: BLE001 optional storage is unbound
            logger.info(
                "[context-collab-artifact] object storage unavailable: %s",
                type(exc).__name__,
            )
        return ContextCollabArtifactObjectFileService(
            artifact_repo=artifact_repo,
            object_storage=object_storage,
            config=config,
        )

    @singleton
    @provider
    def task_trajectory_analyzer(self, injector: Injector) -> TaskTrajectoryAnalyzer:
        """Construct the trajectory analysis multi-executor (REQ-9, P5a).

        Resolves its two optional dependencies the way ``TaskModule`` resolves
        ``OpenApiBotPort`` (try/except → None / default for lightweight DI
        injectors that don't bind the port / config):
        * ``OpenApiBotPort`` — the same bot-caller seam the planner / dispatcher
          uses; only corp/singlebox profiles bind it. Unbound → ``None`` → the
          ``tc_bot`` executor raises ``TrajectoryAnalysisError`` when invoked
          (the ``rule`` executor, being pure-function, still works without it).
        * ``TrajectoryAnalysisConfig`` — from ``ConfigModule`` (the deployment
          ``task_trajectory`` user_config block). Unbound → the analyzer's own
          ``_DefaultAnalysisConfig`` (180s timeout, ``analysis_bot_id=None``).

        Co-located with the assembler so trajectory read + analysis wiring lives
        in one module; lazy (only resolved when the P5b service asks for the
        analyzer, so the existing assembler-binding test is unaffected).
        """
        try:
            bot = injector.get(OpenApiBotPort)
        except Exception as exc:  # noqa: BLE001  unbound in lightweight DI injectors
            logger.info(
                "[task-persistence] OpenApiBotPort 未绑定 → 轨迹分析 tc_bot 执行者不可用:%s: %s",
                type(exc).__name__,
                exc,
            )
            bot = None
        try:
            config = injector.get(TrajectoryAnalysisConfig)
        except Exception as exc:  # noqa: BLE001  ConfigModule 未装配时降级默认
            logger.info(
                "[task-persistence] TrajectoryAnalysisConfig 未绑定 → 使用默认配置:%s: %s",
                type(exc).__name__,
                exc,
            )
            config = None
        return TaskTrajectoryAnalyzer(bot=bot, config=config)

    @singleton
    @provider
    def task_trajectory_service(
        self, injector: Injector
    ) -> TaskTrajectoryServiceProtocol:
        """Construct the trajectory service facade (REQ-8, P5b consumption layer).

        Wires the P4 assembler + P1b repo + P5a analyzer + deployment config
        into the single ``get_trajectory(task_id, *, do_analysis)`` entrypoint.
        The assembler / repo / analyzer are bound just above (or via the
        ``task_trajectory_analyzer`` provider); the config is OPTIONAL — a
        lightweight DI injector that did not bind ``TrajectoryAnalysisConfig``
        (via ``TaskTrajectoryConfigModule``) gets ``config=None``, which the
        service treats as "analysis bot not configured" → ``do_analysis=true``
        raises ``TrajectoryAnalysisNotConfiguredError`` (503); the default read
        path (``do_analysis=false``) never touches the config.

        Bound here (alongside the assembler/analyzer) so the trajectory read +
        analysis + service wiring lives in one module. ``get_trajectory`` is
        async — invokable from the async router handler.
        """
        config: TrajectoryAnalysisConfig | None
        try:
            config = injector.get(TrajectoryAnalysisConfig)
        except Exception as exc:  # noqa: BLE001  ConfigModule 未装配时降级 None
            logger.info(
                "[task-persistence] TrajectoryAnalysisConfig 未绑定 → 轨迹服务分析 bot 未配置:%s: %s",
                type(exc).__name__,
                exc,
            )
            config = None
        # RUNNING 节点会话明细探测的两个可选协作方(决策 #14 精神:未接线 → 探测
        # 整体关闭,do_analysis 传 running_sessions=None,行为与探测前一致):
        # * TaskGraphService — 读 task_execution_graph 现场节点状态/session_id
        #   (TaskModule 单例绑定;轻量 injector 未装 → get 抛 → None);
        # * BcsClientPort — 经 BCS 拉会话明细(profile 模块绑定;community 提供
        #   方者在空配置下可能直接返回 None,同样自然关探测)。
        try:
            graph = injector.get(TaskGraphService)
        except Exception as exc:  # noqa: BLE001  轻量 DI 未装配 TaskModule
            logger.info(
                "[task-persistence] TaskGraphService 未绑定 → RUNNING 会话探测关闭:%s: %s",
                type(exc).__name__,
                exc,
            )
            graph = None
        try:
            bcs = injector.get(BcsClientPort)
        except Exception as exc:  # noqa: BLE001  轻量 DI 未装配 runner profile
            logger.info(
                "[task-persistence] BcsClientPort 未绑定 → RUNNING 会话探测关闭:%s: %s",
                type(exc).__name__,
                exc,
            )
            bcs = None
        # 持有者 bot session_token 解析(方案一:会话历史读口带参与者 Bearer,否则
        # BCS 401 "valid Human identity or Bot token required")。corp 注入直读
        # bcs_bots.session_token 的实现;community 默认 Null(恒 None → 裸 HMAC
        # 尝试,401 再降级);轻量 DI 未绑定 → None 同关。
        try:
            bcs_bot_tokens = injector.get(BcsBotTokenProvider)
        except Exception as exc:  # noqa: BLE001  未装配 provider
            logger.info(
                "[task-persistence] BcsBotTokenProvider 未绑定 → 会话历史匿名读取(401 降级):%s: %s",
                type(exc).__name__,
                exc,
            )
            bcs_bot_tokens = None
        # 引擎侧会话(``agent:main:session:*`` 等)读通道:BaaS Open API
        # (OpenApiBotPort.get_session_messages)。与 tc_bot analyzer 同一端口
        # 单例(task_runner_integration.openapi_bot_port);鉴权面=派发面
        # (同 api_key 同 policy gate)。未装配 → 引擎会话节点逐个 WARNING 降级,
        # BCS 通道与既有行为不受影响。
        try:
            openapi_bot = injector.get(OpenApiBotPort)
        except Exception as exc:  # noqa: BLE001  未装配 runner profile
            logger.info(
                "[task-persistence] OpenApiBotPort 未绑定 → 引擎会话明细读取降级:%s: %s",
                type(exc).__name__,
                exc,
            )
            openapi_bot = None
        return TaskTrajectoryService(
            assembler=injector.get(TaskTrajectoryAssembler),
            repo=injector.get(TaskTrajectoryRepositoryProtocol),
            analyzer=injector.get(TaskTrajectoryAnalyzer),
            config=config,
            graph=graph,
            bcs=bcs,
            bcs_bot_tokens=bcs_bot_tokens,
            openapi_bot=openapi_bot,
        )

    @singleton
    @provider
    def task_context_service(self, injector: Injector) -> TaskContextServiceProtocol:
        """Construct the ``task_context`` facade (spec 2026-09-18): the single对外
        entry for trajectory read + write, relaying to the internal
        ``TaskTrajectoryService`` (bound just above as
        ``TaskTrajectoryServiceProtocol``). External callers Inject
        ``TaskContextServiceProtocol`` (re-exported from
        ``api/task/task_context_service.py``): the 2 HTTP routers go to
        ``get_trajectory``; the engine / task_service / callback_adapter emission
        gates go to ``emit_trajectory_event``
        (fire-and-forget, decision #14). The trajectory repo + emit helpers stay
        internal to the ``task_context.task_trajectory`` sub-module.
        """
        return TaskContextService(
            trajectory_service=injector.get(TaskTrajectoryServiceProtocol),
        )
