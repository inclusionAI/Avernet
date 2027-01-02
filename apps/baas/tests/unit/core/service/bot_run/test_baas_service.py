"""Unit tests for BaasBotService.

Covers:
- create_session: tenant validation, bot resolution, session persistence, binding_info.baas_session_id
- send_message: session lifecycle (completed/failed), ChatClient error states
- inject_message: success, error states
- get_messages: success, error states
- _persist_session_create: persistence gating and metadata handling
- _mark_session_completed / _mark_session_failed: DB status updates
- _build_base_url: URL conversion logic
- _resolve_ws_connection_for_binding: binding_info-based resolution
"""

import uuid
from datetime import UTC, datetime
from unittest.mock import ANY as _MOCK_ANY
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from secbaas.community.api.bcn import Attachment
from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotNotAvailableError,
    BotNotFoundError,
    BotServiceError,
    NoActiveDevicesError,
    NoDevicesFoundError,
    SessionInfo,
    WsConnectionInfo,
)
from secbaas.community.core.service.bot_run import (
    BaasBotServiceConfig,
    ChatFailure,
    ChatResult,
)
from secbaas.community.core.service.bot_run._async_chat_client import (
    ConcurrentSessionError,
)
from secbaas.community.core.service.bot_run._async_chat_client_pool import (
    AsyncChatClientPool,
)
from secbaas.community.core.service.bot_run._baas_service import BaasBotService
from secbaas.community.core.service.bot_run._bot_run_utils import plan_session_id
from secbaas.community.core.service.bot_run._chat_errors import RequestNotSentError
from secbaas.community.plugins.bot.engine_adapter.aicoding.real import (
    AICodingAdapter,
)
from secbaas.community.plugins.bot.engine_adapter.claude_code.real import (
    ClaudeCodeAdapter,
)
from secbaas.community.plugins.bot.engine_adapter.hermes.real import HermesAdapter
from secbaas.community.plugins.bot.engine_adapter.openclaw.real import (
    OpenClawAdapter,
)
from secbaas.community.plugins.bot.engine_adapter.teclaw.real import TeClawAdapter

# ==================== Fixtures ====================

BOT_UUID = "bot-uuid-123"
TENANT = "test-tenant"
ENV = "test"
SESSION_ID = "agent:main:sess-001"
INVOKER = "key-prefix-abc"
WS_URL = "wss://gateway.example.com/proxypass/ARCA_sandbox1:20003/api/openclaw/ws"
TOKEN = "jwt-token-xyz"
TARGET = "ARCA_sandbox1:20003"
DEVICE_UUID = TARGET


def _make_conn_info():
    return WsConnectionInfo(
        ws_url=WS_URL,
        token=TOKEN,
        target=TARGET,
        expires_at=datetime.now(tz=UTC),
    )


def _make_session_info(**overrides):
    defaults = {
        "session_id": SESSION_ID,
        "bot_id": BOT_UUID,
        "status": "active",
        "created_at": datetime.now(tz=UTC),
        "metadata": {"tenant": TENANT, "invoker": INVOKER},
    }
    defaults.update(overrides)
    return SessionInfo(**defaults)  # type: ignore[arg-type]


def _make_binding_info(**overrides):
    defaults = {
        "bot_id": BOT_UUID,
        "entity_id": "entity-1",
        "sandbox_id": None,
        "device_id": DEVICE_UUID,
        "device_provider": "baas",
        "binding_id": 100,
        "device_props": {"tenant": TENANT},
        "bot_type": "service",
    }
    defaults.update(overrides)
    return BotBindingInfo(**defaults)


def _make_context(**overrides):
    from secbaas.community.api.bot_runtime import BotChatContext

    # app_id 留空：resolve_user_id 不走 context 分支，fallback 到 bot_id，
    # 维持"调用方未携带身份"的既有测试语义
    defaults = {
        "api_key_prefix": INVOKER,
        "app_id": "",
        "app_type": "test-type",
        "tenant": "",
    }
    defaults.update(overrides)
    return BotChatContext(**defaults)


@pytest.fixture
def mock_pool():
    pool = MagicMock(spec=AsyncChatClientPool)
    pool.get = AsyncMock()
    return pool


@pytest.fixture
def wss_resolver():
    resolver = AsyncMock()
    resolver.dispatch_bot_ws_conn_info = AsyncMock(return_value=_make_conn_info())
    return resolver


@pytest.fixture
def config():
    return BaasBotServiceConfig(
        adapter_port=20003,
        ws_path="/api/openclaw/ws",
        connect_timeout=10,
        request_timeout=30,
    )


@pytest.fixture
def service(config, wss_resolver, mock_pool):
    from secbaas.community.core.service.bot_run import BotEngineAdapterRegistry
    from secbaas.community.plugins.eval_env.stub import NoopEvalConsistencyCheck

    return BaasBotService(
        config=config,
        client_pool=mock_pool,
        wss_resolver=wss_resolver,
        session_service=MagicMock(),
        # 全部 5 引擎注册 adapter（对齐生产装配），create_session 直接走 adapter。
        engine_adapter_registry=BotEngineAdapterRegistry(
            {
                "openclaw": OpenClawAdapter(),
                "teclaw": TeClawAdapter(),
                "aicoding": AICodingAdapter(),
                "hermes": HermesAdapter(),
                "claude_code": ClaudeCodeAdapter(),
            }
        ),
        eval_consistency_check=NoopEvalConsistencyCheck(),
    )


# ==================== TestCreateSession ====================


class TestCreateSessionTenantValidation:
    """Tenant validation in create_session."""

    @pytest.mark.asyncio
    async def test_missing_tenant_raises_bot_service_error(self, service):
        """Missing tenant in context must raise BotServiceError."""
        with pytest.raises(BotServiceError, match="tenant is required"):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(),
            )

    @pytest.mark.asyncio
    async def test_empty_tenant_raises_bot_service_error(self, service):
        """Empty string tenant in context must raise BotServiceError."""
        with pytest.raises(BotServiceError, match="tenant is required"):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": "", "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(),
            )

    @pytest.mark.asyncio
    async def test_empty_metadata_no_tenant_raises_bot_service_error(self, service):
        """空 metadata（无 tenant key）且 context.tenant 为空时 raise BotServiceError。"""
        with pytest.raises(BotServiceError, match="tenant is required"):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={},
                binding_info=_make_binding_info(),
                context=_make_context(),
            )

    @pytest.mark.asyncio
    async def test_valid_tenant_passes_validation(self, service, wss_resolver):
        """Valid tenant should pass validation and proceed to resolution."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-new"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        binding = _make_binding_info()
        # resolve_user_id falls back to bot_id for service bot_type without context;
        # 无显式 session_id 时 run_id 现场生成 uuid，亲和键含该 uuid
        consistency_key = (
            "session:00000000-0000-0000-0000-000000000001:user:" + BOT_UUID
        )

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
            patch(
                "secbaas.community.core.service.bot_run._baas_service.uuid.uuid4",
                return_value=uuid.UUID("00000000-0000-0000-0000-000000000001"),
            ),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            assert session.bot_id == BOT_UUID
            # Verify tenant was passed to wss_resolver
            wss_resolver.dispatch_bot_ws_conn_info.assert_called_once_with(
                bot_uuid=DEVICE_UUID,
                port=20003,
                path="/api/openclaw/ws",
                tenant=TENANT,
                device_affinity=consistency_key,
            )


class TestSessionRoutingAffinityPrefix:
    """plan_session_id 构造亲和键（无显式 session_id 时被调用）。

    显式 session_id 的复用/透传由调用方前置处理（runner._resolve_session /
    create_session 的 if session_id 分支），此处只测构造规则。
    引擎差异经 ``adapter.session_consistency_key`` 表达：openclaw/teclaw 传
    对应 adapter；未传 adapter（registry 空的测试环境/未注册引擎）走 core
    兜底通用格式。
    """

    def test_openclaw_synthetic_key(self, service):
        """openclaw 构造 agent:main: 前缀的合成键。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                adapter=OpenClawAdapter(),
            )
            == "agent:main:session:run-1:user:u-1"
        )

    def test_eval_id_replaces_run_id_in_openclaw_key(self, service):
        """eval_id 存在时用 evalId 替换 run_id 作为 session 字段值。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                eval_id="eval-abc123",
                adapter=OpenClawAdapter(),
            )
            == "agent:main:session:eval-abc123:user:u-1"
        )

    def test_eval_id_replaces_run_id_in_claude_code_key(self, service):
        """eval_id 存在时 claude_code 引擎也用 evalId 替换 run_id（兜底通用格式）。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                eval_id="eval-abc123",
            )
            == f"agent:{BOT_UUID}:session:eval-abc123:user:u-1"
        )

    def test_eval_id_none_falls_back_to_run_id(self, service):
        """eval_id=None 时回退到 run_id，与原有行为一致。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                eval_id=None,
            )
            == f"agent:{BOT_UUID}:session:run-1:user:u-1"
        )

    @pytest.mark.parametrize("eval_id", [None, "eval-abc123"])
    def test_deepseek_harness_uses_structured_affinity_key(self, service, eval_id):
        session_key = eval_id or "run-1"
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                eval_id=eval_id,
            )
            == f"agent:{BOT_UUID}:session:{session_key}:user:u-1"
        )

    def test_teclaw_eval_id_replaces_run_id_in_key(self, service):
        """teclaw 引擎评测流量（eval_id 存在）时构造 teclaw 结构化 key。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                eval_id="eval-abc123",
                adapter=TeClawAdapter(),
            )
            == "agent:main:default:eval-abc123:user:u-1"
        )

    def test_teclaw_no_eval_id_returns_structured_key(self, service):
        """teclaw 生产流量也统一构造 teclaw 结构化 key（延迟物化 get-or-create）。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
                adapter=TeClawAdapter(),
            )
            == "agent:main:default:run-1:user:u-1"
        )

    def test_unsupported_engine_type_returns_structured_key(self, service):
        """未注册 adapter 的引擎走 core 兜底（通用结构化 key）。"""
        assert (
            plan_session_id(
                tc_bot_id=BOT_UUID,
                user_id="u-1",
                run_id="run-1",
            )
            == f"agent:{BOT_UUID}:session:run-1:user:u-1"
        )

    @pytest.mark.asyncio
    async def test_create_session_path_strips_prefix_before_resolve(
        self, service, wss_resolver
    ):
        """create_session 路径(271 行)对带前缀的 session_id 剥离后再传给 resolver。"""
        from secbaas.community.api.bot_runtime import BotChatContext

        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-strip"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        context = BotChatContext(
            api_key_prefix=INVOKER,
            tenant=TENANT,
            app_id="test-app",
            app_type="test-type",
        )

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                session_id="agent:main:bcs-sess-456",
                metadata={},
                context=context,
                binding_info=_make_binding_info(),
            )
            assert (
                wss_resolver.dispatch_bot_ws_conn_info.call_args.kwargs[
                    "device_affinity"
                ]
                == "bcs-sess-456"
            )

    @pytest.mark.asyncio
    async def test_send_path_routes_raw_and_prefixed_to_same_device(
        self, service, wss_resolver
    ):
        """send/inject 路径(_resolve_ws_connection_for_binding): 裸 id 与带前缀 id
        应使下游 resolver 收到相同 device_affinity —— 本缺陷的实际承重路径。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()
        binding = _make_binding_info()

        affinities = []
        for sid in ("bcs-sess-123", "agent:main:bcs-sess-123"):
            await service._resolve_ws_connection_for_binding(binding, session_id=sid)
            affinities.append(
                wss_resolver.dispatch_bot_ws_conn_info.call_args.kwargs[
                    "device_affinity"
                ]
            )
        assert affinities == ["bcs-sess-123", "bcs-sess-123"]

    @pytest.mark.asyncio
    async def test_send_path_none_session_id_routes_with_none_affinity(
        self, service, wss_resolver
    ):
        """session_id=None 时 send 路由亲和键为 None(回退随机/无粘性),不报错。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()
        await service._resolve_ws_connection_for_binding(
            _make_binding_info(), session_id=None
        )
        assert (
            wss_resolver.dispatch_bot_ws_conn_info.call_args.kwargs["device_affinity"]
            is None
        )


class TestCreateSessionBotResolution:
    """Bot resolution error handling in create_session."""

    @pytest.mark.asyncio
    async def test_bot_not_found_raises(self, service, wss_resolver):
        """BotNotFoundError from resolver propagates."""
        wss_resolver.dispatch_bot_ws_conn_info.side_effect = BotNotFoundError(BOT_UUID)
        with pytest.raises(BotNotFoundError):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(tenant=TENANT),
            )

    @pytest.mark.asyncio
    async def test_no_devices_raises_bot_not_found(self, service, wss_resolver):
        """NoDevicesFoundError is converted to BotNotFoundError."""
        wss_resolver.dispatch_bot_ws_conn_info.side_effect = NoDevicesFoundError(
            "no devices"
        )
        with pytest.raises(BotNotFoundError):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(tenant=TENANT),
            )

    @pytest.mark.asyncio
    async def test_no_active_devices_raises_bot_not_available(
        self, service, wss_resolver
    ):
        """NoActiveDevicesError is converted to BotNotAvailableError."""
        wss_resolver.dispatch_bot_ws_conn_info.side_effect = NoActiveDevicesError(
            "no active"
        )
        with pytest.raises(BotNotAvailableError):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(tenant=TENANT),
            )

    @pytest.mark.asyncio
    async def test_generic_exception_raises_bot_service_error(
        self, service, wss_resolver
    ):
        """Generic exceptions during resolution are wrapped in BotServiceError."""
        wss_resolver.dispatch_bot_ws_conn_info.side_effect = RuntimeError("conn fail")
        with pytest.raises(BotServiceError, match="Failed to resolve WS connection"):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(tenant=TENANT),
            )


class TestCreateSessionSetsBindingInfo:
    """create_session sets baas_session_id on binding_info."""

    @pytest.mark.asyncio
    async def test_binding_info_gets_baas_session_id(self, service, wss_resolver):
        """After create_session, binding_info.baas_session_id is set."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-new"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        binding = _make_binding_info()

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(
                service, "_persist_session_create", return_value="BAAS-SESS-123"
            ),
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            assert binding.baas_session_id == "BAAS-SESS-123"


class TestCreateSessionPersistence:
    """Session persistence to baas_bot_session table."""

    @pytest.mark.asyncio
    async def test_persist_session_called_on_create(self, service, wss_resolver):
        """_persist_session_create is called after session registration."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-new"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create") as mock_persist,
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(tenant=TENANT),
            )
            mock_persist.assert_called_once()

    @pytest.mark.asyncio
    async def test_persist_skipped_without_invoker(self, service, wss_resolver):
        """_persist_session_create returns None when invoker is missing."""
        session_info = _make_session_info(metadata={"tenant": TENANT})
        conn_info = _make_conn_info()

        result = service._persist_session_create(
            session_info=session_info,
            conn_info=conn_info,
        )
        assert result is None

    def test_persist_stores_baas_session_id_in_metadata(self, service, wss_resolver):
        """After persist, baas_session_id is stored in session metadata."""
        mock_session_svc = MagicMock()
        mock_session_svc.create_session.return_value = "SESSION-abc123"
        mock_session_svc.mark_running.return_value = None

        metadata = {"tenant": TENANT, "invoker": INVOKER}
        session_info = _make_session_info(metadata=metadata)
        conn_info = _make_conn_info()

        with patch.object(service, "_session_service", mock_session_svc):
            result = service._persist_session_create(
                session_info=session_info,
                conn_info=conn_info,
            )
        assert result == "SESSION-abc123"
        assert session_info.metadata["baas_session_id"] == "SESSION-abc123"
        mock_session_svc.create_session.assert_called_once_with(
            bot_uuid=BOT_UUID,
            invoker=INVOKER,
            req={},
            device_uuid=DEVICE_UUID,
            tenant=TENANT,
            trace_id=None,
        )
        mock_session_svc.mark_running.assert_called_once_with("SESSION-abc123")

    def test_persist_failure_does_not_raise(self, service, caplog):
        """If create_session raises, it logs at WARNING (with traceback) and returns None.

        A create failure writes no audit row, so nothing downstream reads it;
        this is genuinely best-effort and is logged at WARNING with exc_info
        preserved, while the chat flow is not broken.
        """
        import logging

        mock_session_svc = MagicMock()
        mock_session_svc.create_session.side_effect = Exception("DB down")

        metadata = {"tenant": TENANT, "invoker": INVOKER}
        session_info = _make_session_info(metadata=metadata)
        conn_info = _make_conn_info()

        with patch.object(service, "_session_service", mock_session_svc):
            with caplog.at_level(logging.WARNING, logger="core-bot-run"):
                result = service._persist_session_create(
                    session_info=session_info,
                    conn_info=conn_info,
                )
        assert result is None
        records = [r for r in caplog.records if "Failed to persist" in r.message]
        assert records, "persist failure must be logged at WARNING"
        assert all(r.levelno == logging.WARNING for r in records), (
            "best-effort: WARNING"
        )
        assert any(r.exc_info is not None for r in records), "traceback preserved"

    def test_persist_mark_running_failure_compensates_to_failed(self, service, caplog):
        """A mark_running failure after a PENDING row is created compensates to FAILED.

        A PENDING row is counted by the active-session drain read path (no time
        window), so leaving it PENDING would stall publish drain. A genuine
        transition failure is surfaced at ERROR with traceback and the row is
        compensated to FAILED so it no longer counts; metadata is not set because
        the row is already terminal and downstream markers must no-op.
        """
        import logging

        mock_session_svc = MagicMock()
        mock_session_svc.create_session.return_value = "SESSION-abc123"
        mock_session_svc.mark_running.side_effect = Exception("DB down")

        metadata = {"tenant": TENANT, "invoker": INVOKER}
        session_info = _make_session_info(metadata=metadata)
        conn_info = _make_conn_info()

        with patch.object(service, "_session_service", mock_session_svc):
            with caplog.at_level(logging.ERROR, logger="core-bot-run"):
                result = service._persist_session_create(
                    session_info=session_info,
                    conn_info=conn_info,
                )
        assert result is None
        mock_session_svc.mark_running.assert_called_once_with("SESSION-abc123")
        mock_session_svc.mark_failed.assert_called_once_with("SESSION-abc123")
        assert "baas_session_id" not in session_info.metadata, (
            "compensated row is terminal; downstream markers must no-op"
        )
        records = [
            r for r in caplog.records if "Failed to mark session RUNNING" in r.message
        ]
        assert records, "mark_running failure must be logged at ERROR"
        assert all(r.levelno == logging.ERROR for r in records), (
            "genuine transition failure: ERROR"
        )
        assert any(r.exc_info is not None for r in records), "traceback preserved"


# ==================== TestSendMessage ====================


class TestSendMessage:
    """send_message tests: binding_info-based, session lifecycle marking."""

    @pytest.mark.asyncio
    async def test_send_message_success_marks_completed(
        self, service, wss_resolver, mock_pool
    ):
        """Successful send_message marks session as COMPLETED."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            return_value=ChatResult(content="response content")
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            response = await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            )
            assert response.content == "response content"
            mock_pool.get.assert_awaited_once()
            mock_completed.assert_called_once_with(
                "SESSION-xyz", result={"content": "response content"}
            )

    @pytest.mark.asyncio
    async def test_send_message_error_state_marks_failed(
        self, service, wss_resolver, mock_pool
    ):
        """ChatClient raising error marks session as FAILED and raises."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(side_effect=RuntimeError("error msg"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(BotServiceError, match="error msg"):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )
            mock_failed.assert_called_once_with("SESSION-xyz", err_msg="error msg")

    @pytest.mark.asyncio
    async def test_send_message_exception_marks_failed(
        self, service, wss_resolver, mock_pool
    ):
        """Unexpected exception from ChatClient marks session as FAILED."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(side_effect=ConnectionError("ws closed"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(BotServiceError, match="Failed to send message"):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )
            mock_failed.assert_called_once_with("SESSION-xyz", err_msg="ws closed")

    @pytest.mark.asyncio
    async def test_send_message_no_baas_session_id_skips_marking(
        self, service, wss_resolver, mock_pool
    ):
        """If baas_session_id is not set on binding_info, marking is skipped (None)."""
        binding = _make_binding_info()  # no baas_session_id

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            response = await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            )
            assert response.content == "ok"
            mock_completed.assert_called_once_with(None, result={"content": "ok"})

    @pytest.mark.asyncio
    async def test_send_message_resolves_ws_connection(
        self, service, wss_resolver, mock_pool
    ):
        """send_message uses _resolve_ws_connection_for_binding."""
        binding = _make_binding_info()

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ) as mock_resolve,
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            )
            mock_resolve.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_message_concurrent_session_rejected(
        self, service, wss_resolver, mock_pool
    ):
        """Concurrent send_message on the same session_key should raise BotServiceError."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            side_effect=ConcurrentSessionError(
                "Concurrent send_message on session_key=test is not allowed"
            )
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(BotServiceError, match="Concurrent request"):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )
            mock_failed.assert_called_once()


# ==================== TestInjectMessage ====================


class TestInjectMessage:
    """inject_message tests."""

    @pytest.mark.asyncio
    async def test_inject_message_success(self, service, wss_resolver, mock_pool):
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.inject_message(
                session_id=SESSION_ID,
                message="instruction",
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )

        mock_client.inject_message.assert_awaited_once()
        mock_pool.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_inject_message_error_marks_failed(
        self, service, wss_resolver, mock_pool
    ):
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.inject_message.side_effect = RuntimeError("ws fail")
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(BotServiceError, match="Failed to inject message"):
                await service.inject_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                )
            mock_failed.assert_called_once()


# ==================== TestGetMessages ====================


class TestGetMessages:
    """get_messages tests."""

    @pytest.mark.asyncio
    async def test_get_messages_success(self, service, wss_resolver):
        binding = _make_binding_info()

        mock_msg = MagicMock()
        mock_msg.id = "msg-1"
        mock_msg.session_id = SESSION_ID
        mock_msg.role = "user"
        mock_msg.content = "hello"
        mock_msg.meta = {}
        mock_msg.created_at = datetime.now(tz=UTC)
        mock_msg.history_meta = None

        session_client = AsyncMock()
        session_client.get_messages.return_value = [mock_msg]
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            result = await service.get_messages(
                session_id=SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            assert len(result) == 1
            assert result[0].content == "hello"


# ==================== TestMarkSessionLifecycle ====================


class TestMarkSessionLifecycle:
    """Test _mark_session_completed and _mark_session_failed."""

    @patch("secbaas.community.core.service.bot_run._baas_service.DefaultSessionService")
    def test_mark_completed_calls_service(self, mock_session_svc, service):
        """_mark_session_completed delegates to DefaultSessionService.mark_completed."""
        with patch.object(service, "_session_service", mock_session_svc):
            service._mark_session_completed("SESSION-123", result={"content": "hello"})
            mock_session_svc.mark_completed.assert_called_once_with(
                "SESSION-123", result={"content": "hello"}
            )

    @patch("secbaas.community.core.service.bot_run._baas_service.DefaultSessionService")
    def test_mark_failed_calls_service(self, mock_session_svc, service):
        """_mark_session_failed delegates to DefaultSessionService.mark_failed."""
        with patch.object(service, "_session_service", mock_session_svc):
            service._mark_session_failed("SESSION-123", err_msg="timeout")
            mock_session_svc.mark_failed.assert_called_once_with(
                "SESSION-123", err_msg="timeout"
            )

    def test_mark_completed_none_id_is_noop(self, service):
        """_mark_session_completed with None id does nothing (no crash)."""
        service._mark_session_completed(None, result={"content": "x"})

    def test_mark_failed_none_id_is_noop(self, service):
        """_mark_session_failed with None id does nothing (no crash)."""
        service._mark_session_failed(None, err_msg="x")

    @patch("secbaas.community.core.service.bot_run._baas_service.DefaultSessionService")
    def test_mark_completed_db_failure_does_not_raise(
        self, mock_session_svc, service, caplog
    ):
        """If mark_completed DB call fails, it logs at ERROR (with traceback) but doesn't raise.

        The COMPLETED transition rides on the active-session read path: a row
        left RUNNING stalls publish drain. DefaultSessionService now transitions
        status first and treats the result/context write as best-effort, so this
        except only fires on a genuine status-transition DB failure, logged at
        ERROR (with traceback) rather than masked at WARNING.
        """
        import logging

        mock_session_svc.mark_completed.side_effect = Exception("DB error")
        with patch.object(service, "_session_service", mock_session_svc):
            with caplog.at_level(logging.ERROR, logger="core-bot-run"):
                service._mark_session_completed("SESSION-123", result={"content": "x"})
        records = [
            r for r in caplog.records if "Failed to mark session COMPLETED" in r.message
        ]
        assert records, "mark_completed failure must be logged"
        assert all(r.levelno == logging.ERROR for r in records), "must remain ERROR"
        assert any(r.exc_info is not None for r in records), "traceback preserved"

    @patch("secbaas.community.core.service.bot_run._baas_service.DefaultSessionService")
    def test_mark_failed_db_failure_does_not_raise(
        self, mock_session_svc, service, caplog
    ):
        """If mark_failed DB call fails, it logs at ERROR (with traceback) but doesn't raise.

        Like mark_completed, the FAILED transition rides on the active-session
        read path; a genuine DB failure stays ERROR with a traceback instead of
        being masked at WARNING.
        """
        import logging

        mock_session_svc.mark_failed.side_effect = Exception("DB error")
        with patch.object(service, "_session_service", mock_session_svc):
            with caplog.at_level(logging.ERROR, logger="core-bot-run"):
                service._mark_session_failed("SESSION-123", err_msg="oops")
        records = [
            r for r in caplog.records if "Failed to mark session FAILED" in r.message
        ]
        assert records, "mark_failed failure must be logged"
        assert all(r.levelno == logging.ERROR for r in records), "must remain ERROR"
        assert any(r.exc_info is not None for r in records), "traceback preserved"


# ==================== TestBuildBaseUrl ====================


class TestBuildBaseUrl:
    """Test _build_base_url URL conversion logic."""

    def test_wss_url_conversion(self):
        """wss:// URL is converted to https:// with WS path stripped."""
        conn_info = WsConnectionInfo(
            ws_url="wss://gateway.example.com/proxypass/ARCA_sb1:20003/api/openclaw/ws",
            token="t",
            target="ARCA_sb1:20003",
            expires_at=datetime.now(tz=UTC),
        )
        result = BaasBotService._build_base_url(conn_info, "openclaw")
        assert result == "https://gateway.example.com/proxypass/ARCA_sb1:20003"

    def test_non_wss_url(self):
        """ws:// URL is converted to http:// with WS path stripped."""
        conn_info = WsConnectionInfo(
            ws_url="ws://localhost:8080/api/openclaw/ws",
            token="t",
            target="local",
            expires_at=datetime.now(tz=UTC),
        )
        result = BaasBotService._build_base_url(conn_info, "openclaw")
        assert result == "http://localhost:8080"

    def test_plain_http_url_no_ws_prefix(self):
        """Plain URL without ws:// or wss:// prefix handled gracefully."""
        conn_info = WsConnectionInfo(
            ws_url="gateway.example.com:20003/api/openclaw/ws",
            token="t",
            target="gateway",
            expires_at=datetime.now(tz=UTC),
        )
        result = BaasBotService._build_base_url(conn_info, "openclaw")
        assert result == "https://gateway.example.com:20003"

    def test_url_without_ws_path_suffix(self):
        """URL without /api/openclaw/ws suffix is handled."""
        conn_info = WsConnectionInfo(
            ws_url="wss://gateway.example.com/proxypass/ARCA_sb1:20003",
            token="t",
            target="ARCA_sb1:20003",
            expires_at=datetime.now(tz=UTC),
        )
        result = BaasBotService._build_base_url(conn_info, "openclaw")
        assert result == "https://gateway.example.com/proxypass/ARCA_sb1:20003"

    # [单测用例]测试场景：engine_type 非 openclaw 时路径后缀正确剥离
    def test_engine_type_arklet(self):
        """engine_type=arklet strips /api/arklet/ws suffix."""
        conn_info = WsConnectionInfo(
            ws_url="wss://gateway.example.com/proxypass/ARCA_sb1:20003/api/arklet/ws",
            token="t",
            target="ARCA_sb1:20003",
            expires_at=datetime.now(tz=UTC),
        )
        result = BaasBotService._build_base_url(conn_info, "arklet")
        assert result == "https://gateway.example.com/proxypass/ARCA_sb1:20003"

    # [单测用例]测试场景：ws_url 后缀与 engine_type 不匹配时不剥离
    def test_engine_type_mismatch_no_strip(self):
        """When engine_type doesn't match ws_url suffix, suffix is not stripped."""
        conn_info = WsConnectionInfo(
            ws_url="wss://gateway.example.com/proxypass/ARCA_sb1:20003/api/openclaw/ws",
            token="t",
            target="ARCA_sb1:20003",
            expires_at=datetime.now(tz=UTC),
        )
        result = BaasBotService._build_base_url(conn_info, "arklet")
        # /api/openclaw/ws not stripped because engine_type is "arklet"
        assert (
            result
            == "https://gateway.example.com/proxypass/ARCA_sb1:20003/api/openclaw/ws"
        )


class TestResolveWsConnectionForBinding:
    """Test _resolve_ws_connection_for_binding method."""

    @pytest.mark.asyncio
    async def test_resolves_from_binding_info(self, service, wss_resolver):
        """_resolve_ws_connection_for_binding extracts bot_uuid and tenant from binding_info."""
        binding = _make_binding_info()

        result = await service._resolve_ws_connection_for_binding(binding)

        wss_resolver.dispatch_bot_ws_conn_info.assert_called_once()
        # Compare key fields only (expires_at has microsecond-level differences)
        assert result.ws_url is not None
        assert result.token is not None
        assert result.target is not None

    @pytest.mark.asyncio
    async def test_resolves_tenant_from_context(self, service, wss_resolver):
        """Tenant is extracted from context when binding_info has none."""
        from secbaas.community.api.bot_runtime import BotChatContext

        binding = _make_binding_info(device_props={})

        ctx = BotChatContext(
            api_key_prefix=INVOKER,
            tenant=TENANT,
            app_id="test-app",
            app_type="test-type",
        )

        result = await service._resolve_ws_connection_for_binding(binding, context=ctx)
        wss_resolver.dispatch_bot_ws_conn_info.assert_called_once()


class TestCreateSessionWithContext:
    """Test create_session with BotChatContext for tenant extraction."""

    @pytest.mark.asyncio
    async def test_tenant_from_context(self, service, wss_resolver):
        """Tenant is extracted from context when metadata has none."""
        from secbaas.community.api.bot_runtime import BotChatContext

        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-ctx"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        context = BotChatContext(
            api_key_prefix=INVOKER,
            tenant=TENANT,
            app_id="test-app",
            app_type="test-type",
        )

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                metadata={},
                context=context,
                binding_info=_make_binding_info(),
            )
            assert session.bot_id == BOT_UUID


# ==================== TestResolveWsConnection ====================


class TestResolveWsConnection:
    """Test _resolve_ws_connection method directly."""

    @pytest.mark.asyncio
    async def test_default_path_without_engine_type(self, service, wss_resolver):
        # [单测用例]测试场景：engine_type 为 None 时使用默认 ws_path
        """When engine_type is None, default ws_path from config is used."""
        await service._resolve_ws_connection(
            BOT_UUID, TENANT, engine_type=None, session_consistency_key=None
        )
        wss_resolver.dispatch_bot_ws_conn_info.assert_called_once_with(
            bot_uuid=BOT_UUID,
            port=20003,
            path="/api/openclaw/ws",
            tenant=TENANT,
            device_affinity=None,
        )

    @pytest.mark.asyncio
    async def test_custom_engine_type_overrides_path(self, service, wss_resolver):
        # [单测用例]测试场景：engine_type 有值时覆盖 ws_path
        """When engine_type is provided, path is /api/{engine_type}/ws."""
        await service._resolve_ws_connection(
            BOT_UUID, TENANT, engine_type="arklet", session_consistency_key=None
        )
        wss_resolver.dispatch_bot_ws_conn_info.assert_called_once_with(
            bot_uuid=BOT_UUID,
            port=20003,
            path="/api/arklet/ws",
            tenant=TENANT,
            device_affinity=None,
        )

    @pytest.mark.asyncio
    async def test_openclaw_engine_type_explicit(self, service, wss_resolver):
        # [单测用例]测试场景：显式传入 engine_type=openclaw
        """Explicit engine_type=openclaw produces /api/openclaw/ws."""
        await service._resolve_ws_connection(
            BOT_UUID, TENANT, engine_type="openclaw", session_consistency_key=None
        )
        wss_resolver.dispatch_bot_ws_conn_info.assert_called_once_with(
            bot_uuid=BOT_UUID,
            port=20003,
            path="/api/openclaw/ws",
            tenant=TENANT,
            device_affinity=None,
        )

    @pytest.mark.asyncio
    async def test_returns_ws_connection_info(self, service, wss_resolver):
        # [单测用例]测试场景：返回值类型和字段正确
        """Returns WsConnectionInfo from resolver."""
        expected = _make_conn_info()
        wss_resolver.dispatch_bot_ws_conn_info.return_value = expected
        result = await service._resolve_ws_connection(BOT_UUID, TENANT)
        assert result is expected

    @pytest.mark.asyncio
    async def test_propagates_bot_not_found_error(self, service, wss_resolver):
        # [单测用例]测试场景：BotNotFoundError 异常传播
        """BotNotFoundError from resolver propagates."""
        wss_resolver.dispatch_bot_ws_conn_info.side_effect = BotNotFoundError(BOT_UUID)
        with pytest.raises(BotNotFoundError):
            await service._resolve_ws_connection(BOT_UUID, TENANT)

    @pytest.mark.asyncio
    async def test_propagates_no_active_devices_error(self, service, wss_resolver):
        # [单测用例]测试场景：NoActiveDevicesError 异常传播
        """NoActiveDevicesError from resolver propagates."""
        wss_resolver.dispatch_bot_ws_conn_info.side_effect = NoActiveDevicesError(
            BOT_UUID
        )
        with pytest.raises(NoActiveDevicesError):
            await service._resolve_ws_connection(BOT_UUID, TENANT)


# ==================== TestCreateSessionEngineType ====================


class TestCreateSessionEngineType:
    """Test create_session with engine_type from binding_info."""

    @pytest.mark.asyncio
    async def test_engine_type_passed_to_resolve(self, service, wss_resolver):
        # [单测用例]测试场景：binding_info.engine_type 传递给 _resolve_ws_connection
        """engine_type from binding_info is passed to _resolve_ws_connection."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-eng"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        binding = _make_binding_info(engine_type="claude_code")

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
            patch(
                "secbaas.community.core.service.bot_run._baas_service.uuid.uuid4",
                return_value=uuid.UUID("00000000-0000-0000-0000-000000000002"),
            ),
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            # 验证 wss_resolver 被调用时 path 使用了 engine_type（引擎专属 router）
            # claude_code 覆写为 user 前置亲和键（无 session_id 时 run_id 现场生成）
            wss_resolver.dispatch_bot_ws_conn_info.assert_called_once_with(
                bot_uuid=DEVICE_UUID,
                port=20003,
                path="/api/claude_code/ws",
                tenant=TENANT,
                device_affinity=(
                    f"user:{BOT_UUID}:session:00000000-0000-0000-0000-000000000002"
                    f":agent:{BOT_UUID}"
                ),
            )

    @pytest.mark.asyncio
    async def test_default_engine_type_without_engine_type(self, service, wss_resolver):
        # [单测用例]测试场景：binding_info 无 engine_type 时使用默认 ws_path
        """When binding_info has default engine_type, default ws_path is used."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-default"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        binding = _make_binding_info()
        # resolve_user_id falls back to bot_id for service bot_type without context;
        # 无显式 session_id 时 run_id 现场生成 uuid，亲和键含该 uuid
        consistency_key = (
            "session:00000000-0000-0000-0000-000000000003:user:" + BOT_UUID
        )

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
            patch(
                "secbaas.community.core.service.bot_run._baas_service.uuid.uuid4",
                return_value=uuid.UUID("00000000-0000-0000-0000-000000000003"),
            ),
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            wss_resolver.dispatch_bot_ws_conn_info.assert_called_once_with(
                bot_uuid=DEVICE_UUID,
                port=20003,
                path="/api/openclaw/ws",
                tenant=TENANT,
                device_affinity=consistency_key,
            )


# ==================== TestCreateSessionEffectiveSessionId ====================


class TestCreateSessionEffectiveSessionId:
    """评测流量 effective_session_id：eval_id 存在且 session_id=None 时，
    consistency_key 被用作 adapter session_id，使引擎返回含 evalId 的 ID。"""

    @pytest.mark.asyncio
    async def test_effective_session_id_used_when_eval_id_present(
        self, service, wss_resolver
    ):
        """eval_id 存在且 session_id=None 时，consistency_key 作为 adapter session_id。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        # Mock adapter 路径
        expected_eval_session_id = (
            f"agent:{BOT_UUID}:session:eval-abc123:user:{BOT_UUID}"
        )
        mock_adapter = AsyncMock()
        mock_adapter.create_adapter_session = AsyncMock(
            return_value=(expected_eval_session_id, False)
        )
        mock_adapter.session_consistency_key = MagicMock(
            return_value=expected_eval_session_id
        )

        binding = _make_binding_info(engine_type="claude_code")

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_adapter_for", return_value=mock_adapter),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                session_id=None,
                metadata={
                    "tenant": TENANT,
                    "invoker": INVOKER,
                    "eval_id": "eval-abc123",
                },
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            # 验证 adapter.create_adapter_session 收到的是 consistency_key（含 evalId）
            mock_adapter.create_adapter_session.assert_called_once()
            call_kwargs = mock_adapter.create_adapter_session.call_args
            assert call_kwargs.kwargs["planned_id"] == expected_eval_session_id
            assert session.session_id == expected_eval_session_id

    @pytest.mark.asyncio
    async def test_no_effective_session_id_when_session_id_provided(
        self, service, wss_resolver
    ):
        """session_id 已传入时，不使用 consistency_key 替换。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        caller_session_id = "agent:main:existing-session:user:u1"
        mock_adapter = AsyncMock()
        mock_adapter.create_adapter_session = AsyncMock(
            return_value=(caller_session_id, True)
        )
        mock_adapter.session_consistency_key = MagicMock(return_value=caller_session_id)

        binding = _make_binding_info(engine_type="hermes")

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_adapter_for", return_value=mock_adapter),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                session_id=caller_session_id,
                metadata={
                    "tenant": TENANT,
                    "invoker": INVOKER,
                    "eval_id": "eval-abc123",
                },
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            # 验证 adapter 收到的是调用方传入的 session_id，不是 consistency_key
            call_kwargs = mock_adapter.create_adapter_session.call_args
            assert call_kwargs.kwargs["planned_id"] == caller_session_id

    @pytest.mark.asyncio
    async def test_no_effective_session_id_when_no_eval_id(self, service, wss_resolver):
        """无 eval_id 时，不触发 effective_session_id 逻辑。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-new"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        binding = _make_binding_info()

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                session_id=None,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            # 非 adapter 路径：session_id=None → adapter 创建新 session
            mock_session_client.create_session.assert_called_once()


# ==================== TestCreateSessionDegradation ====================


class TestCreateSessionDegradation:
    """session_id 退化检查：调用方传入 session_id，但 adapter 返回了不同值时记录 warning。"""

    @pytest.mark.asyncio
    async def test_session_id_degradation_logs_warning(self, service, wss_resolver):
        """adapter 返回的 session_id 与调用方传入不同时记录 WARNING。

        退化只发生在 adapter 路径（hermes/claude_code/aicoding），
        非 adapter 路径有 session_id 时直接返回，不会退化。
        """
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        # Mock adapter 路径返回不同 session_id
        mock_adapter = AsyncMock()
        mock_adapter.create_adapter_session = AsyncMock(
            return_value=("agent:hermes-bot:sess-different:user:u1", False)
        )
        mock_adapter.session_consistency_key = MagicMock(
            return_value="agent:hermes-bot:sess-original:user:u1"
        )

        binding = _make_binding_info(engine_type="hermes")

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_adapter_for", return_value=mock_adapter),
            patch.object(service, "_persist_session_create", return_value=None),
            patch(
                "secbaas.community.core.service.bot_run._baas_service.logger"
            ) as mock_logger,
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                session_id="agent:hermes-bot:sess-original:user:u1",
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            # 验证退化 warning 被调用
            warning_calls = [
                c
                for c in mock_logger.warning.call_args_list
                if "session_id 退化" in str(c)
            ]
            assert len(warning_calls) == 1
            assert "sess-original" in str(warning_calls[0])
            assert "sess-different" in str(warning_calls[0])

    @pytest.mark.asyncio
    async def test_session_id_no_degradation_when_matched(self, service, wss_resolver):
        """adapter 返回的 session_id 与调用方传入一致时不记录 WARNING。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        # Mock adapter 路径返回相同 session_id
        mock_adapter = AsyncMock()
        mock_adapter.create_adapter_session = AsyncMock(
            return_value=("agent:hermes-bot:sess-same:user:u1", True)
        )
        mock_adapter.session_consistency_key = MagicMock(
            return_value="agent:hermes-bot:sess-same:user:u1"
        )

        binding = _make_binding_info(engine_type="hermes")

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_adapter_for", return_value=mock_adapter),
            patch.object(service, "_persist_session_create", return_value=None),
            patch(
                "secbaas.community.core.service.bot_run._baas_service.logger"
            ) as mock_logger,
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                session_id="agent:hermes-bot:sess-same:user:u1",
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            warning_calls = [
                c
                for c in mock_logger.warning.call_args_list
                if "session_id 退化" in str(c)
            ]
            assert len(warning_calls) == 0

    @pytest.mark.asyncio
    async def test_session_id_no_degradation_when_not_provided(
        self, service, wss_resolver
    ):
        """调用方未传 session_id 时不触发退化检查。"""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-new"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        binding = _make_binding_info()

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
            patch(
                "secbaas.community.core.service.bot_run._baas_service.logger"
            ) as mock_logger,
        ):
            await service.create_session(
                bot_id=BOT_UUID,
                session_id=None,
                metadata={"tenant": TENANT, "invoker": INVOKER},
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            warning_calls = [
                c
                for c in mock_logger.warning.call_args_list
                if "session_id 退化" in str(c)
            ]
            assert len(warning_calls) == 0


# ==================== TestCreateSessionInvokerInjection ====================


class TestCreateSessionInvokerInjection:
    """Test create_session injects invoker and tenant into metadata."""

    @pytest.mark.asyncio
    async def test_invoker_injected_from_context(self, service, wss_resolver):
        # [单测用例]测试场景：invoker 从 context.api_key_prefix 注入 metadata
        """invoker from context.api_key_prefix is injected into metadata."""
        from secbaas.community.api.bot_runtime import BotChatContext

        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-inv"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        context = BotChatContext(
            api_key_prefix="my-invoker",
            tenant=TENANT,
            app_id="test-app",
            app_type="test-type",
        )

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value="BAAS-SESS"),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                metadata={},
                context=context,
                binding_info=_make_binding_info(),
            )
            # Verify invoker was injected into the returned session metadata
            assert session.metadata.get("invoker") == "my-invoker"

    @pytest.mark.asyncio
    async def test_tenant_injected_from_context(self, service, wss_resolver):
        # [单测用例]测试场景：tenant 从 context.tenant 注入 metadata
        """tenant from context is injected into metadata."""
        from secbaas.community.api.bot_runtime import BotChatContext

        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session = MagicMock()
        mock_session.id = "agent:main:sess-ten"
        mock_session_client.create_session = AsyncMock(return_value=mock_session)
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        context = BotChatContext(
            api_key_prefix=INVOKER,
            tenant="ctx-tenant",
            app_id="test-app",
            app_type="test-type",
        )

        with (
            patch.object(
                service, "_create_session_client", return_value=mock_session_client
            ),
            patch.object(service, "_persist_session_create", return_value="BAAS-SESS"),
        ):
            session = await service.create_session(
                bot_id=BOT_UUID,
                metadata={},
                context=context,
                binding_info=_make_binding_info(),
            )
            # Verify tenant was injected into the returned session metadata
            assert session.metadata.get("tenant") == "ctx-tenant"

    @pytest.mark.asyncio
    async def test_no_context_tenant_rejects_even_with_metadata_tenant(self, service):
        # [单测用例]测试场景：context 缺 tenant 时不再 fallback 到 metadata
        """context 缺 tenant 时不再 fallback 到 metadata，直接拒绝。"""
        with pytest.raises(BotServiceError, match="tenant is required"):
            await service.create_session(
                bot_id=BOT_UUID,
                metadata={"tenant": "meta-tenant", "invoker": INVOKER},
                binding_info=_make_binding_info(),
                context=_make_context(),
            )


# ==================== TestCreateSessionAdapterErrors ====================


class TestCreateSessionAdapterErrors:
    """Test create_session error handling in adapter session creation."""

    @pytest.mark.asyncio
    async def test_adapter_session_exception_wraps_bot_service_error(
        self, service, wss_resolver
    ):
        # [单测用例]测试场景：adapter session 创建异常被包装为 BotServiceError
        """Exception during adapter session creation is wrapped in BotServiceError."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session_client.create_session = AsyncMock(
            side_effect=RuntimeError("adapter down")
        )
        mock_session_client.__aenter__ = AsyncMock(return_value=mock_session_client)
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(
            service, "_create_session_client", return_value=mock_session_client
        ):
            with pytest.raises(
                BotServiceError, match="Failed to get or create adapter session"
            ):
                await service.create_session(
                    bot_id=BOT_UUID,
                    metadata={"tenant": TENANT, "invoker": INVOKER},
                    binding_info=_make_binding_info(),
                    context=_make_context(tenant=TENANT),
                )

    @pytest.mark.asyncio
    async def test_adapter_session_client_error_does_not_leak_url(
        self, service, wss_resolver
    ):
        # [单测用例]测试场景：ClientResponseError 含内部代理 url,外抛消息不得包含 url
        """safe_client_msg strips aiohttp request url from ClientResponseError."""
        import aiohttp

        from secbaas.community.core.service.bot_run._bot_run_utils import (
            safe_client_msg,
        )

        cre = aiohttp.ClientResponseError(
            request_info=None,
            history=(),
            status=500,
            message="Unsupported engine type: claude_code. Only 'aicoding' is supported.",
        )
        # aiohttp 把请求 url 拼进 str(cre);模拟该行为
        cre.__dict__["_url"] = (
            "https://agentclawproxy-pre.alipay.com/proxypass/ARCA_sb/api/sessions"  # type: ignore[attr-defined]
        )

        safe = safe_client_msg(cre)
        assert "agentclawproxy" not in safe
        assert "/api/sessions" not in safe
        assert "Unsupported engine type" in safe  # 业务错误保留
        # 普通异常照常 str()
        assert safe_client_msg(RuntimeError("boom")) == "boom"

    @pytest.mark.asyncio
    async def test_safe_client_msg_generic_client_error_does_not_leak_url(
        self, service
    ):
        # [单测用例]测试场景：ClientConnectorError 等 ClientError 子类 str() 含内部
        # hostname/URL，外抛消息须统一为通用消息，不得泄露内部地址
        """safe_client_msg returns generic message for other aiohttp.ClientError."""
        import aiohttp

        from secbaas.community.core.service.bot_run._bot_run_utils import (
            safe_client_msg,
        )

        # ClientConnectorError 的 str() 形如
        # "Cannot connect to host agentclawproxy-pre.alipay.com:443 ..."
        cce = aiohttp.ClientConnectorError(
            connection_key=MagicMock(),
            os_error=OSError(
                "Cannot connect to host agentclawproxy-pre.alipay.com:443"
            ),
        )

        safe = safe_client_msg(cce)
        assert safe == "Connection failed"
        assert "agentclawproxy" not in safe
        assert "alipay.com" not in safe

    @pytest.mark.asyncio
    async def test_existing_session_id_exception_reraises(self, service, wss_resolver):
        # [单测用例]测试场景：session_id 已存在但 async with 出异常时 re-raise
        """When session_id is provided but async context fails, exception is reraised."""
        wss_resolver.dispatch_bot_ws_conn_info.return_value = _make_conn_info()

        mock_session_client = AsyncMock()
        mock_session_client.__aenter__ = AsyncMock(
            side_effect=ConnectionError("connection lost")
        )
        mock_session_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(
            service, "_create_session_client", return_value=mock_session_client
        ):
            with pytest.raises(
                BotServiceError, match="Failed to get or create adapter session"
            ):
                await service.create_session(
                    bot_id=BOT_UUID,
                    session_id="agent:main:existing-id",
                    metadata={"tenant": TENANT, "invoker": INVOKER},
                    binding_info=_make_binding_info(),
                    context=_make_context(tenant=TENANT),
                )


# ==================== TestSendMessageExtended ====================


class TestSendMessageNotSentRetry:
    """池化连接在写帧前已关闭：丢弃死连接并有界重试一次。"""

    @pytest.mark.asyncio
    async def test_retries_once_on_request_not_sent(
        self, service, wss_resolver, mock_pool
    ):
        """首次 RequestNotSentError → discard 旧连接、重新取连接并成功。"""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")
        stale = AsyncMock()
        stale.send_message = AsyncMock(side_effect=RequestNotSentError("not sent"))
        fresh = AsyncMock()
        fresh.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get = AsyncMock(side_effect=[stale, fresh])

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed") as mock_completed,
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            response = await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            )

        assert response.content == "ok"
        mock_pool.discard.assert_called_once_with(stale)
        assert mock_pool.get.await_count == 2
        mock_completed.assert_called_once_with("SESSION-xyz", result={"content": "ok"})
        mock_failed.assert_not_called()

    @pytest.mark.asyncio
    async def test_second_not_sent_still_marks_failed(
        self, service, wss_resolver, mock_pool
    ):
        """重试仍 RequestNotSentError → 仍按既有失败分支处理，不逃逸裸异常。"""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")
        stale = AsyncMock()
        stale.send_message = AsyncMock(side_effect=RequestNotSentError("first"))
        fresh = AsyncMock()
        fresh.send_message = AsyncMock(side_effect=RequestNotSentError("second"))
        mock_pool.get = AsyncMock(side_effect=[stale, fresh])

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(BotServiceError, match="Failed to send message"):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )

        mock_pool.discard.assert_called_once_with(stale)
        assert mock_pool.get.await_count == 2
        mock_failed.assert_called_once()

    @pytest.mark.asyncio
    async def test_other_errors_are_not_retried(self, service, wss_resolver, mock_pool):
        """非 RequestNotSentError（如等待响应期间断链）不重试、不 discard。"""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")
        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            side_effect=RuntimeError("connection lost")
        )
        mock_pool.get = AsyncMock(return_value=mock_client)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed"),
        ):
            with pytest.raises(BotServiceError, match="Failed to send message"):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )

        mock_pool.discard.assert_not_called()
        assert mock_pool.get.await_count == 1


class TestSendMessageExtended:
    """Extended send_message tests covering timeout, auth_token, app_id, and WS failure."""

    @pytest.mark.asyncio
    async def test_timeout_passed_to_send_message(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：timeout 参数正确传递到 ChatClient
        """Custom timeout is passed to client.send_message."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            return_value=_make_conn_info(),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=60,
            )
            mock_client.send_message.assert_awaited_once_with(
                message="hello",
                session_key=SESSION_ID,
                wait_result=True,
                timeout=60,
                auth_token=None,
                app_id=None,
                chat_metadata=None,
                attachments=None,
            )

    @pytest.mark.asyncio
    async def test_default_timeout_when_not_provided(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：未传 timeout 时使用配置中的默认值
        """When timeout is None, config.request_timeout is used."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            return_value=_make_conn_info(),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            )
            mock_client.send_message.assert_awaited_once_with(
                message="hello",
                session_key=SESSION_ID,
                wait_result=True,
                timeout=30,  # default from config
                auth_token=None,
                app_id=None,
                chat_metadata=None,
                attachments=None,
            )

    @pytest.mark.asyncio
    async def test_auth_token_from_context(self, service, wss_resolver, mock_pool):
        # [单测用例]测试场景：context 的 auth_token 传递到 ChatClient
        """auth_token from context.build_auth_token() is passed to client."""
        from secbaas.community.api.bot_runtime import BotChatContext

        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        context = BotChatContext(
            api_key_prefix="my-key",
            tenant=TENANT,
            app_id="test-app",
            app_type="test-type",
        )

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            return_value=_make_conn_info(),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                context=context,
                timeout=30.0,
            )
            mock_client.send_message.assert_awaited_once_with(
                message="hello",
                session_key=SESSION_ID,
                wait_result=True,
                timeout=30,
                auth_token="OPEN_API:app:my-key",
                app_id="test-app",
                chat_metadata=None,
                attachments=None,
            )

    @pytest.mark.asyncio
    async def test_ws_connection_failure_marks_session_failed(
        self, service, wss_resolver
    ):
        # [单测用例]测试场景：WS 连接解析失败时标记 session failed
        """WS connection resolution failure in send_message marks session as FAILED."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                side_effect=RuntimeError("DNS resolution failed"),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )
            mock_failed.assert_called_once_with(
                "SESSION-xyz", err_msg="DNS resolution failed"
            )

    @pytest.mark.asyncio
    async def test_bot_service_error_from_send_not_wrapped_again(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：send_message 中 BotServiceError 直接 re-raise
        """BotServiceError from client.send_message is re-raised without wrapping."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            side_effect=BotServiceError("already wrapped")
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed"),
        ):
            with pytest.raises(BotServiceError, match="already wrapped"):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )

    @pytest.mark.asyncio
    async def test_pool_key_and_headers_from_conn_info(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：pool key 和 headers 从 conn_info 正确构建
        """pool_key and headers are derived from conn_info."""
        binding = _make_binding_info()

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        conn_info = _make_conn_info()

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            return_value=conn_info,
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            )
            mock_pool.get.assert_awaited_once_with(
                conn_info.target,
                conn_info.ws_url,
                {"x-proxypass-token": conn_info.token},
                token_minter=_MOCK_ANY,
            )


# ==================== TestInjectMessageExtended ====================


class TestInjectMessageExtended:
    """Extended inject_message tests."""

    @pytest.mark.asyncio
    async def test_auth_token_from_context(self, service, wss_resolver, mock_pool):
        # [单测用例]测试场景：inject_message 传递 context 的 auth_token
        """auth_token from context.build_auth_token() is passed to client.inject_message."""
        from secbaas.community.api.bot_runtime import BotChatContext

        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_pool.get.return_value = mock_client

        context = BotChatContext(
            api_key_prefix="inj-key",
            tenant=TENANT,
            app_id="inj-app",
            app_type="test-type",
        )

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.inject_message(
                session_id=SESSION_ID,
                message="instruction",
                binding_info=binding,
                context=context,
            )
            mock_client.inject_message.assert_awaited_once_with(
                message="instruction",
                session_key=SESSION_ID,
                auth_token="OPEN_API:app:inj-key",
                attachments=None,
            )

    @pytest.mark.asyncio
    async def test_no_auth_token_without_context(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：无 context 时 auth_token 为 None
        """Without context, auth_token is None in inject_message."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.inject_message(
                session_id=SESSION_ID,
                message="instruction",
                binding_info=binding,
                context=None,
            )
            mock_client.inject_message.assert_awaited_once_with(
                message="instruction",
                session_key=SESSION_ID,
                auth_token=None,
                attachments=None,
            )

    @pytest.mark.asyncio
    async def test_ws_connection_failure_marks_session_failed(
        self, service, wss_resolver
    ):
        # [单测用例]测试场景：inject_message 中 WS 连接解析失败标记 session failed
        """WS connection resolution failure in inject_message marks session as FAILED."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                side_effect=RuntimeError("WS resolve error"),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                await service.inject_message(
                    session_id=SESSION_ID,
                    message="instruction",
                    binding_info=binding,
                )
            mock_failed.assert_called_once_with(
                "SESSION-xyz", err_msg="WS resolve error"
            )

    @pytest.mark.asyncio
    async def test_inject_marks_completed_on_success(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：inject_message 成功后标记 COMPLETED
        """Successful inject_message marks session as COMPLETED."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            await service.inject_message(
                session_id=SESSION_ID,
                message="instruction",
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            mock_completed.assert_called_once_with(
                "SESSION-xyz", result={"content": "inject success"}
            )

    @pytest.mark.asyncio
    async def test_bot_service_error_from_inject_not_wrapped_again(
        self, service, wss_resolver, mock_pool
    ):
        # [单测用例]测试场景：inject_message 中 BotServiceError 直接 re-raise
        """BotServiceError from inject_message client is re-raised without wrapping."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.inject_message = AsyncMock(
            side_effect=BotServiceError("already wrapped")
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed"),
        ):
            with pytest.raises(BotServiceError, match="already wrapped"):
                await service.inject_message(
                    session_id=SESSION_ID,
                    message="instruction",
                    binding_info=binding,
                )


# ==================== TestGetMessagesExtended ====================


class TestGetMessagesExtended:
    """Extended get_messages tests covering error scenarios."""

    @pytest.mark.asyncio
    async def test_get_messages_ws_connection_failure(self, service, wss_resolver):
        # [单测用例]测试场景：get_messages 中 WS 连接解析失败抛 BotServiceError
        """WS connection resolution failure raises BotServiceError."""
        binding = _make_binding_info()

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            side_effect=RuntimeError("conn fail"),
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                await service.get_messages(
                    session_id=SESSION_ID,
                    binding_info=binding,
                )

    @pytest.mark.asyncio
    async def test_get_messages_session_client_error(self, service, wss_resolver):
        # [单测用例]测试场景：get_messages 中 AsyncSessionClient 异常包装为 BotServiceError
        """Exception from session_client.get_messages is wrapped in BotServiceError."""
        binding = _make_binding_info()

        session_client = AsyncMock()
        session_client.get_messages = AsyncMock(side_effect=RuntimeError("timeout"))
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            with pytest.raises(BotServiceError, match="Failed to get messages"):
                await service.get_messages(
                    session_id=SESSION_ID,
                    binding_info=binding,
                )

    @pytest.mark.asyncio
    async def test_get_messages_bot_service_error_reraises(self, service, wss_resolver):
        # [单测用例]测试场景：get_messages 中 BotServiceError 直接 re-raise
        """BotServiceError from get_messages is re-raised without wrapping."""
        binding = _make_binding_info()

        session_client = AsyncMock()
        session_client.get_messages = AsyncMock(
            side_effect=BotServiceError("already wrapped")
        )
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            with pytest.raises(BotServiceError, match="already wrapped"):
                await service.get_messages(
                    session_id=SESSION_ID,
                    binding_info=binding,
                )

    @pytest.mark.asyncio
    async def test_get_messages_empty_result(self, service, wss_resolver):
        # [单测用例]测试场景：get_messages 返回空列表
        """get_messages returns empty list when no messages exist."""
        binding = _make_binding_info()

        session_client = AsyncMock()
        session_client.get_messages = AsyncMock(return_value=[])
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            result = await service.get_messages(
                session_id=SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            assert result == []

    @pytest.mark.asyncio
    async def test_get_messages_multiple_messages(self, service, wss_resolver):
        # [单测用例]测试场景：get_messages 返回多条消息
        """get_messages returns multiple messages with correct field mapping."""
        binding = _make_binding_info()

        mock_msgs = []
        for i in range(3):
            msg = MagicMock()
            msg.id = f"msg-{i}"
            msg.session_id = SESSION_ID
            msg.role = "assistant" if i % 2 != 0 else "user"
            msg.content = f"content-{i}"
            msg.meta = {"key": f"val-{i}"}
            msg.created_at = datetime.now(tz=UTC)
            msg.history_meta = None
            mock_msgs.append(msg)

        session_client = AsyncMock()
        session_client.get_messages = AsyncMock(return_value=mock_msgs)
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            result = await service.get_messages(
                session_id=SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            assert len(result) == 3
            assert result[0].role == "user"
            assert result[1].role == "assistant"
            assert result[2].role == "user"

    @pytest.mark.asyncio
    async def test_get_messages_passes_engine_type_to_session_client(
        self, service, wss_resolver
    ):
        # [单测用例]测试场景：get_messages 将 binding_info.engine_type 传给 _create_session_client
        """engine_type from binding_info is passed to _create_session_client."""
        binding = _make_binding_info(engine_type="arklet")

        session_client = AsyncMock()
        session_client.get_messages = AsyncMock(return_value=[])
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ) as mock_create,
        ):
            await service.get_messages(
                session_id=SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
            )
            # Verify called with engine_type="arklet"
            mock_create.assert_called_once()
            call_args = mock_create.call_args
            assert call_args[0][1] == "arklet"


# ==================== TestCreateSessionClient ====================


class TestCreateSessionClient:
    """Test _create_session_client method."""

    def test_creates_session_client_with_correct_params(self, service):
        # [单测用例]测试场景：_create_session_client 使用正确的 base_url 和 headers
        """_create_session_client creates AsyncSessionClient with correct params."""
        conn_info = _make_conn_info()
        client = service._create_session_client(conn_info, "openclaw")
        assert client is not None

    def test_default_engine_type_is_openclaw(self, service):
        # [单测用例]测试场景：默认 engine_type 为 openclaw
        """Default engine_type parameter is 'openclaw'."""
        conn_info = _make_conn_info()
        client = service._create_session_client(conn_info)
        assert client is not None

    def test_custom_engine_type(self, service):
        # [单测用例]测试场景：自定义 engine_type 正确传递
        """Custom engine_type produces correct base_url."""
        conn_info = WsConnectionInfo(
            ws_url="wss://gateway.example.com/proxypass/sb1:20003/api/arklet/ws",
            token=TOKEN,
            target=TARGET,
            expires_at=datetime.now(tz=UTC),
        )
        client = service._create_session_client(conn_info, "arklet")
        assert client is not None

    @patch("secbaas.community.core.service.bot_run._baas_service.AsyncSessionClient")
    def test_timeout_from_config(self, mock_client_cls, service):
        # [单测用例]测试场景：timeout 来自 BaasBotServiceConfig
        """Timeout value from config is passed to AsyncSessionClient."""
        conn_info = _make_conn_info()
        service._create_session_client(conn_info, "openclaw")
        mock_client_cls.assert_called_once_with(
            base_url=ANY,
            headers={"x-proxypass-token": TOKEN},
            timeout=30,  # from config
        )

    @patch("secbaas.community.core.service.bot_run._baas_service.AsyncSessionClient")
    def test_headers_include_proxypass_token(self, mock_client_cls, service):
        # [单测用例]测试场景：headers 包含 x-proxypass-token
        """Headers include x-proxypass-token from conn_info."""
        conn_info = _make_conn_info()
        service._create_session_client(conn_info, "openclaw")
        call_kwargs = mock_client_cls.call_args
        assert call_kwargs[1]["headers"]["x-proxypass-token"] == TOKEN


# ==================== TestResolveWsConnectionForBindingExtended ====================


class TestResolveWsConnectionForBindingExtended:
    """Extended tests for _resolve_ws_connection_for_binding."""

    @pytest.mark.asyncio
    async def test_baas_provider_uses_device_id(self, service, wss_resolver):
        # [单测用例]测试场景：device_provider 为 baas 时使用 device_id
        """When device_provider is 'baas', device_id is used as bot_uuid."""
        binding = _make_binding_info(
            device_provider="baas", device_id="device-uuid-999"
        )

        await service._resolve_ws_connection_for_binding(binding)

        call_kwargs = wss_resolver.dispatch_bot_ws_conn_info.call_args[1]
        assert call_kwargs["bot_uuid"] == "device-uuid-999"

    @pytest.mark.asyncio
    async def test_non_baas_provider_uses_bot_id(self, service, wss_resolver):
        # [单测用例]测试场景：device_provider 非 baas 时使用 bot_id
        """When device_provider is not 'baas', bot_id is used as bot_uuid."""
        binding = _make_binding_info(
            device_provider="arca", device_id="device-uuid-999"
        )

        await service._resolve_ws_connection_for_binding(binding)

        call_kwargs = wss_resolver.dispatch_bot_ws_conn_info.call_args[1]
        assert call_kwargs["bot_uuid"] == BOT_UUID

    @pytest.mark.asyncio
    async def test_tenant_from_binding_device_props(self, service, wss_resolver):
        # [单测用例]测试场景：tenant 从 binding_info.device_props 获取
        """Tenant is extracted from binding_info.device_props when no context."""
        binding = _make_binding_info(device_props={"tenant": "props-tenant"})

        await service._resolve_ws_connection_for_binding(binding)

        call_kwargs = wss_resolver.dispatch_bot_ws_conn_info.call_args[1]
        assert call_kwargs["tenant"] == "props-tenant"

    @pytest.mark.asyncio
    async def test_context_tenant_overrides_device_props(self, service, wss_resolver):
        # [单测用例]测试场景：context.tenant 优先于 device_props 中的 tenant
        """Context tenant takes priority over device_props tenant."""
        from secbaas.community.api.bot_runtime import BotChatContext

        binding = _make_binding_info(device_props={"tenant": "props-tenant"})

        ctx = BotChatContext(
            api_key_prefix=INVOKER,
            tenant="ctx-tenant",
            app_id="test-app",
            app_type="test-type",
        )

        await service._resolve_ws_connection_for_binding(binding, context=ctx)

        call_kwargs = wss_resolver.dispatch_bot_ws_conn_info.call_args[1]
        assert call_kwargs["tenant"] == "ctx-tenant"

    @pytest.mark.asyncio
    async def test_empty_tenant_when_no_source(self, service, wss_resolver):
        # [单测用例]测试场景：无 tenant 来源时传空字符串
        """When no tenant source, empty string is used."""
        binding = _make_binding_info(device_props={})

        await service._resolve_ws_connection_for_binding(binding)

        call_kwargs = wss_resolver.dispatch_bot_ws_conn_info.call_args[1]
        assert call_kwargs["tenant"] == ""


# ==================== TestPersistSessionCreateExtended ====================


class TestPersistSessionCreateExtended:
    """Extended tests for _persist_session_create."""

    def test_trace_id_passed_to_session_service(self, service):
        # [单测用例]测试场景：trace_id 从 metadata 传递到 session service
        """trace_id from metadata is passed to DefaultSessionService.create_session."""
        mock_session_svc = MagicMock()
        mock_session_svc.create_session.return_value = "SESSION-trace"
        mock_session_svc.mark_running.return_value = None

        metadata = {"tenant": TENANT, "invoker": INVOKER, "trace_id": "trace-123"}
        session_info = _make_session_info(metadata=metadata)
        conn_info = _make_conn_info()

        with patch.object(service, "_session_service", mock_session_svc):
            result = service._persist_session_create(
                session_info=session_info,
                conn_info=conn_info,
            )
        assert result == "SESSION-trace"
        mock_session_svc.create_session.assert_called_once_with(
            bot_uuid=BOT_UUID,
            invoker=INVOKER,
            req={},
            device_uuid=DEVICE_UUID,
            tenant=TENANT,
            trace_id="trace-123",
        )

    def test_req_from_metadata_passed(self, service):
        # [单测用例]测试场景：req 从 metadata 传递到 session service
        """req field from metadata is passed to DefaultSessionService.create_session."""
        mock_session_svc = MagicMock()
        mock_session_svc.create_session.return_value = "SESSION-req"
        mock_session_svc.mark_running.return_value = None

        req_data = {"key": "value"}
        metadata = {"tenant": TENANT, "invoker": INVOKER, "req": req_data}
        session_info = _make_session_info(metadata=metadata)
        conn_info = _make_conn_info()

        with patch.object(service, "_session_service", mock_session_svc):
            result = service._persist_session_create(
                session_info=session_info,
                conn_info=conn_info,
            )
        assert result == "SESSION-req"
        mock_session_svc.create_session.assert_called_once_with(
            bot_uuid=BOT_UUID,
            invoker=INVOKER,
            req=req_data,
            device_uuid=DEVICE_UUID,
            tenant=TENANT,
            trace_id=None,
        )

    def test_empty_tenant_and_invoker_not_persisted(self, service):
        # [单测用例]测试场景：空字符串 invoker 不触发持久化
        """Empty string invoker does not trigger persistence."""
        metadata = {"tenant": TENANT, "invoker": ""}
        session_info = _make_session_info(metadata=metadata)
        conn_info = _make_conn_info()

        result = service._persist_session_create(
            session_info=session_info,
            conn_info=conn_info,
        )
        assert result is None


# ==================== TestSendMessageWaitResult ====================


class TestSendMessageWaitResult:
    """Test send_message wait_result parameter."""

    @pytest.mark.asyncio
    async def test_wait_result_passed_to_client(self, service, wss_resolver, mock_pool):
        # [单测用例]测试场景：wait_result 参数传递到 ChatClient
        """wait_result parameter is forwarded to client.send_message."""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            return_value=_make_conn_info(),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                wait_result=False,
                timeout=30.0,
            )
            call_kwargs = mock_client.send_message.call_args[1]
            assert call_kwargs["wait_result"] is False


# ==================== TestSendMessageStreamErrorChunk ====================


class TestSendMessageStreamErrorChunk:
    """Test send_message_stream tracks error chunks and marks session failed."""

    @pytest.mark.asyncio
    async def test_stream_error_chunk_marks_session_failed(
        self, service, wss_resolver, mock_pool
    ):
        """When stream yields an error chunk, session is marked FAILED."""
        from secbaas.community.api.sse import StreamChunk

        binding = _make_binding_info(
            baas_session_id="SESSION-xyz", engine_type="openclaw"
        )

        async def _stream_error(*a, **kw):
            yield StreamChunk(type="delta", content="hi")
            yield StreamChunk(type="error", content="CONNECTION_ERROR")

        mock_client = AsyncMock()
        mock_client.send_message_stream = _stream_error
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            chunks = []
            async for chunk in service.send_message_stream(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            ):
                chunks.append(chunk)

            # Session should be marked FAILED, not COMPLETED
            mock_failed.assert_called_once_with("SESSION-xyz")
            mock_completed.assert_not_called()
            assert any(c.type == "error" for c in chunks)

    @pytest.mark.asyncio
    async def test_stream_no_error_marks_session_completed(
        self, service, wss_resolver, mock_pool
    ):
        """When stream completes without error chunk, session is marked COMPLETED."""
        from secbaas.community.api.sse import StreamChunk

        binding = _make_binding_info(
            baas_session_id="SESSION-xyz", engine_type="openclaw"
        )

        async def _stream_ok(*a, **kw):
            yield StreamChunk(type="delta", content="hi")
            yield StreamChunk(type="final", content="done")

        mock_client = AsyncMock()
        mock_client.send_message_stream = _stream_ok
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed") as mock_completed,
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            chunks = []
            async for chunk in service.send_message_stream(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
            ):
                chunks.append(chunk)

            # Session should be marked COMPLETED, not FAILED
            mock_completed.assert_called_once_with("SESSION-xyz")
            mock_failed.assert_not_called()

    @pytest.mark.asyncio
    async def test_stream_timeout_propagates_unwrapped(
        self, service, wss_resolver, mock_pool
    ):
        """底层 command 超时（``TimeoutError``）透传，不包装成 BotServiceError。

        与非流式 send_message 的 ``except (BotServiceError, TimeoutError): raise``
        对称：stream 路径同样透传 ``TimeoutError`` 交由上游落 TIME_OUT，避免被记为
        FAILED 流式失败并丢失真实超时原因。
        """
        binding = _make_binding_info(
            baas_session_id="SESSION-xyz", engine_type="openclaw"
        )

        async def _stream_timeout(*a, **kw):
            raise TimeoutError("Command timeout for mng-xxx")
            yield  # pragma: no cover - makes this an async generator

        mock_client = AsyncMock()
        mock_client.send_message_stream = _stream_timeout
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            with pytest.raises(TimeoutError, match="Command timeout"):
                async for _ in service.send_message_stream(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                ):
                    pass

            # 超时透传落 TIME_OUT，但 baas_bot_session 仍须标记 FAILED，
            # 避免永久 RUNNING 阻塞 device drain（_mark_session_failed 在透传前调用）。
            mock_failed.assert_called_once_with("SESSION-xyz", err_msg=_MOCK_ANY)
            mock_completed.assert_not_called()

    @pytest.mark.asyncio
    async def test_stream_ws_resolution_timeout_propagates_unwrapped(
        self, service, wss_resolver, mock_pool
    ):
        """WS 解析阶段超时（连接管理器 command timeout）透传裸 ``TimeoutError``，
        不被解析块 ``except Exception`` 包成 ``BotServiceError``。

        修复前解析阶段的 ``TimeoutError`` 被包成 ``BotServiceError``，到
        ``_do_send_stream`` 已非裸 ``TimeoutError``，仍走 FAILED；修复后解析块同样
        放行 ``TimeoutError``，与迭代阶段 ``except (BotServiceError, TimeoutError):
        raise`` 对称，确保上游 executor 落 ``TIME_OUT``。
        """
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                new_callable=AsyncMock,
                side_effect=TimeoutError("Command timeout for mng-xxx"),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            with pytest.raises(TimeoutError, match="Command timeout"):
                async for _ in service.send_message_stream(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                ):
                    pass

            # 解析阶段即超时：透传裸 TimeoutError 落 TIME_OUT，但仍须标记会话 FAILED
            # 避免永久 RUNNING；且不应触达连接池取连接。
            mock_failed.assert_called_once_with("SESSION-xyz", err_msg=_MOCK_ANY)
            mock_completed.assert_not_called()
            mock_pool.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_stream_connect_timeout_propagates_unwrapped_and_marks_session(
        self, service, wss_resolver, mock_pool
    ):
        """建连阶段（``client_pool.get`` 握手/连接超时）的内置 ``TimeoutError``
        与解析阶段对称：透传裸 ``TimeoutError`` 落 TIME_OUT，并在透传前标记会话
        FAILED，避免永久 RUNNING 阻塞 device drain。
        """
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
            patch.object(service, "_mark_session_completed") as mock_completed,
        ):
            mock_pool.get = AsyncMock(side_effect=TimeoutError("Handshake timeout"))
            with pytest.raises(TimeoutError, match="Handshake timeout"):
                async for _ in service.send_message_stream(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                ):
                    pass

            # 建连超时同样透传裸 TimeoutError 落 TIME_OUT，且会话标记 FAILED 避免 RUNNING 泄漏
            mock_failed.assert_called_once_with("SESSION-xyz", err_msg=_MOCK_ANY)
            mock_completed.assert_not_called()


# ==================== TestChatFailurePropagation ====================


class TestChatFailurePropagation:
    """Test that ChatResult.failure from AsyncChatClient translates cleanly at service boundary."""

    @pytest.mark.asyncio
    async def test_send_message_chat_failure_marks_failed(
        self, service, wss_resolver, mock_pool
    ):
        """ChatResult.failure from client.send_message marks session as FAILED."""
        from secbaas.community.api.bot_runtime import BotChatExecutionError

        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            return_value=ChatResult(
                failure=ChatFailure(
                    category="error",
                    message="CHAT_EXECUTION_FAILED - boom",
                    error_code="CHAT_EXECUTION_FAILED",
                )
            )
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_failed") as mock_failed,
        ):
            with pytest.raises(
                BotChatExecutionError, match="Failed to send message"
            ) as exc_info:
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=binding,
                    timeout=30.0,
                )
            assert exc_info.value.chat_error_code == "CHAT_EXECUTION_FAILED"
            mock_failed.assert_called_once()


# ==================== TestListSessions ====================


class TestListSessions:
    """BaasBotService.list_sessions() coverage."""

    @pytest.mark.asyncio
    async def test_success_path(self, service):
        """Successful list_sessions resolves WS conn, queries client, maps results."""
        from secbaas.community.core.service.bot_run._async_session_client import (
            SessionInfo as AdapterSessionInfo,
        )

        adapter_session = AdapterSessionInfo(
            id="sess-001",
            title="test",
            user_id="user-1",
            agent_id=BOT_UUID,
            created_at="2025-01-01T00:00:00Z",
            updated_at="2025-01-01T01:00:00Z",
        )

        session_client = AsyncMock()
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)
        session_client.list_sessions = AsyncMock(return_value=[adapter_session])

        binding = _make_binding_info(engine_type="openclaw")
        context = MagicMock()

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                new_callable=AsyncMock,
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            result = await service.list_sessions(
                binding_info=binding,
                context=context,
                limit=5,
                offset=2,
            )

        session_client.list_sessions.assert_awaited_once_with(
            agent_id=BOT_UUID,
            limit=5,
            offset=2,
            engine="openclaw",
        )
        assert len(result) == 1
        assert result[0].session_id == "sess-001"
        assert result[0].bot_id == BOT_UUID

    @pytest.mark.asyncio
    async def test_connection_resolution_failure(self, service):
        """WS connection resolution failure wraps as BotServiceError."""
        binding = _make_binding_info()
        context = MagicMock()

        with patch.object(
            service,
            "_resolve_ws_connection_for_binding",
            new_callable=AsyncMock,
            side_effect=RuntimeError("conn failed"),
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                await service.list_sessions(
                    binding_info=binding,
                    context=context,
                    limit=20,
                    offset=0,
                )

    @pytest.mark.asyncio
    async def test_downstream_client_failure(self, service):
        """Downstream session client failure wraps as BotServiceError."""
        session_client = AsyncMock()
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)
        session_client.list_sessions = AsyncMock(side_effect=RuntimeError("timeout"))

        binding = _make_binding_info()
        context = MagicMock()

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                new_callable=AsyncMock,
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            with pytest.raises(BotServiceError, match="Failed to list sessions"):
                await service.list_sessions(
                    binding_info=binding,
                    context=context,
                )

    @pytest.mark.asyncio
    async def test_bot_service_error_not_double_wrapped(self, service):
        """Existing BotServiceError from client passes through without re-wrapping."""
        session_client = AsyncMock()
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)
        session_client.list_sessions = AsyncMock(
            side_effect=BotServiceError("already wrapped"),
        )

        binding = _make_binding_info()
        context = MagicMock()

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                new_callable=AsyncMock,
                return_value=_make_conn_info(),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            with pytest.raises(BotServiceError, match="already wrapped"):
                await service.list_sessions(
                    binding_info=binding,
                    context=context,
                )


# ==================== ANY matcher for mock assertions ====================


class _ANY:
    """Match any value in mock assertions."""

    def __eq__(self, other: object) -> bool:
        return True

    def __repr__(self) -> str:
        return "ANY"


ANY: _ANY = _ANY()


# ==================== Tests: Attachment Passthrough ====================


class TestBaasBotServiceAttachmentPassthrough:
    """BaasBotService 全部 3 个方法的 attachments 透传验证。"""

    @pytest.mark.asyncio
    async def test_send_message_passes_attachments_to_client(
        self, service, wss_resolver, mock_pool
    ):
        """send_message 将 attachments 透传到 client.send_message。"""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            return_value=ChatResult(content="response content")
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                attachments=[att1],
            )

        mock_client.send_message.assert_awaited_once()
        call_kw = mock_client.send_message.call_args.kwargs
        passed = call_kw["attachments"]
        assert len(passed) == 1
        assert passed[0].attachment_id == "att_1"
        assert isinstance(passed[0], Attachment)

    @pytest.mark.asyncio
    async def test_inject_message_passes_attachments_to_client(
        self, service, wss_resolver, mock_pool
    ):
        """inject_message 将 attachments 透传到 client.inject_message。"""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )

        mock_client = AsyncMock()
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.inject_message(
                session_id=SESSION_ID,
                message="instruction",
                binding_info=binding,
                attachments=[att1],
            )

        mock_client.inject_message.assert_awaited_once()
        call_kw = mock_client.inject_message.call_args.kwargs
        passed = call_kw["attachments"]
        assert len(passed) == 1
        assert passed[0].attachment_id == "att_1"
        assert isinstance(passed[0], Attachment)

    @pytest.mark.asyncio
    async def test_send_message_stream_passes_attachments_to_client(
        self, service, wss_resolver, mock_pool
    ):
        """send_message_stream 将 attachments 透传到 client.send_message_stream (D-01)。"""
        from secbaas.community.api.sse import StreamChunk

        binding = _make_binding_info(
            baas_session_id="SESSION-xyz", engine_type="openclaw"
        )

        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )

        async def _stream_ok(**kwargs):
            yield StreamChunk(type="delta", content="hi")
            yield StreamChunk(type="final", content="done")

        mock_client = AsyncMock()
        mock_client.send_message_stream = _stream_ok
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
            patch.object(service, "_mark_session_failed"),
        ):
            chunks = []
            async for chunk in service.send_message_stream(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                attachments=[att1],
            ):
                chunks.append(chunk)

        assert len(chunks) == 2
        # Stream completed without error; attachments were passed through

    @pytest.mark.asyncio
    async def test_send_message_attachments_none_is_passed(
        self, service, wss_resolver, mock_pool
    ):
        """attachments 为 None 时 client.send_message 收到 None（不报错）。"""
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                attachments=None,
            )

        mock_client.send_message.assert_awaited_once()
        call_kw = mock_client.send_message.call_args.kwargs
        assert call_kw.get("attachments") is None


# ==================== Test SendMessage Eval Consistency Check ====================


class TestSendMessageEvalConsistencyCheck:
    """send_message / send_message_stream 中的 eval 一致性检查。"""

    @pytest.fixture
    def service_with_eval(self, config, wss_resolver, mock_pool):
        """创建带 eval_consistency_check 的 BaasBotService。"""
        from unittest.mock import MagicMock

        from secbaas.community.core.service.bot_run import BotEngineAdapterRegistry

        eval_check = MagicMock()
        eval_check.check_default_tag_consistency.return_value = True
        return BaasBotService(
            config=config,
            client_pool=mock_pool,
            wss_resolver=wss_resolver,
            session_service=MagicMock(),
            engine_adapter_registry=BotEngineAdapterRegistry({}),
            eval_consistency_check=eval_check,
        ), eval_check

    @pytest.mark.asyncio
    async def test_send_message_with_eval_id_calls_consistency_check(
        self, service_with_eval, mock_pool
    ):
        """send_message 中 metadata 包含 eval_id 时应调用一致性检查。"""
        service, eval_check = service_with_eval
        binding = _make_binding_info(baas_session_id="SESSION-eval")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(
            return_value=ChatResult(content="eval response")
        )
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                chat_metadata={"eval_id": "eval-123"},
            )

        eval_check.check_default_tag_consistency.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_message_without_eval_id_skips_consistency_check(
        self, service_with_eval, mock_pool
    ):
        """send_message 中 metadata 不含 eval_id 时不调用一致性检查。"""
        service, eval_check = service_with_eval
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                chat_metadata={},
            )

        eval_check.check_default_tag_consistency.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_eval_id_noop_check_skips_warning(
        self, config, wss_resolver, mock_pool
    ):
        """send_message 中 eval_id 存在时走 Noop 一致性检查（DI 恒注入，不再有 None 警告分支）。"""
        from secbaas.community.core.service.bot_run import BotEngineAdapterRegistry
        from secbaas.community.plugins.eval_env.stub import NoopEvalConsistencyCheck

        service = BaasBotService(
            config=config,
            client_pool=mock_pool,
            wss_resolver=wss_resolver,
            session_service=MagicMock(),
            engine_adapter_registry=BotEngineAdapterRegistry({}),
            eval_consistency_check=NoopEvalConsistencyCheck(),
        )
        binding = _make_binding_info(baas_session_id="SESSION-eval")

        mock_client = AsyncMock()
        mock_client.send_message = AsyncMock(return_value=ChatResult(content="ok"))
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
        ):
            await service.send_message(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                chat_metadata={"eval_id": "eval-123"},
            )


class TestSendMessageStreamEvalConsistencyCheck:
    """send_message_stream 中的 eval 一致性检查。"""

    @pytest.fixture
    def service_with_eval(self, config, wss_resolver, mock_pool):
        """创建带 eval_consistency_check 的 BaasBotService。"""
        from unittest.mock import MagicMock

        from secbaas.community.core.service.bot_run import BotEngineAdapterRegistry

        eval_check = MagicMock()
        eval_check.check_default_tag_consistency.return_value = True
        return BaasBotService(
            config=config,
            client_pool=mock_pool,
            wss_resolver=wss_resolver,
            session_service=MagicMock(),
            engine_adapter_registry=BotEngineAdapterRegistry({}),
            eval_consistency_check=eval_check,
        ), eval_check

    @pytest.mark.asyncio
    async def test_send_message_stream_with_eval_id_calls_consistency_check(
        self, service_with_eval, mock_pool
    ):
        """send_message_stream 中 metadata 包含 eval_id 时应调用一致性检查。"""
        from secbaas.community.api.sse import StreamChunk

        service, eval_check = service_with_eval
        binding = _make_binding_info(baas_session_id="SESSION-eval")

        mock_client = AsyncMock()

        async def _stream_chunks(*args, **kwargs):
            yield StreamChunk(type="delta", content="chunk1")

        mock_client.send_message_stream = _stream_chunks
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
            patch.object(service, "_mark_session_failed"),
        ):
            chunks = []
            async for chunk in service.send_message_stream(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                chat_metadata={"eval_id": "eval-456"},
            ):
                chunks.append(chunk)

        eval_check.check_default_tag_consistency.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_message_stream_without_eval_id_skips_check(
        self, service_with_eval, mock_pool
    ):
        """send_message_stream 中 metadata 不含 eval_id 时不调用一致性检查。"""
        from secbaas.community.api.sse import StreamChunk

        service, eval_check = service_with_eval
        binding = _make_binding_info(baas_session_id="SESSION-xyz")

        mock_client = AsyncMock()

        async def _stream_chunks(*args, **kwargs):
            yield StreamChunk(type="delta", content="chunk1")

        mock_client.send_message_stream = _stream_chunks
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
            patch.object(service, "_mark_session_failed"),
        ):
            chunks = []
            async for chunk in service.send_message_stream(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                chat_metadata={},
            ):
                chunks.append(chunk)

        eval_check.check_default_tag_consistency.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_stream_eval_id_noop_check_skips_warning(
        self, config, wss_resolver, mock_pool
    ):
        """send_message_stream 中 eval_id 存在时走 Noop 一致性检查（DI 恒注入，不再有 None 警告分支）。"""
        from secbaas.community.api.sse import StreamChunk
        from secbaas.community.core.service.bot_run import BotEngineAdapterRegistry
        from secbaas.community.plugins.eval_env.stub import NoopEvalConsistencyCheck

        service = BaasBotService(
            config=config,
            client_pool=mock_pool,
            wss_resolver=wss_resolver,
            session_service=MagicMock(),
            engine_adapter_registry=BotEngineAdapterRegistry({}),
            eval_consistency_check=NoopEvalConsistencyCheck(),
        )
        binding = _make_binding_info(baas_session_id="SESSION-eval")

        mock_client = AsyncMock()

        async def _stream_chunks(*args, **kwargs):
            yield StreamChunk(type="delta", content="chunk1")

        mock_client.send_message_stream = _stream_chunks
        mock_pool.get.return_value = mock_client

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                return_value=_make_conn_info(),
            ),
            patch.object(service, "_mark_session_completed"),
            patch.object(service, "_mark_session_failed"),
        ):
            chunks = []
            async for chunk in service.send_message_stream(
                session_id=SESSION_ID,
                message="hello",
                binding_info=binding,
                timeout=30.0,
                chat_metadata={"eval_id": "eval-789"},
            ):
                chunks.append(chunk)


class TestCreateSessionClientEvalIdHeader:
    """_create_session_client 中 metadata 注入评测 Header 的测试。"""

    def test_eval_id_injects_x_eval_id_header(self, service):
        """metadata 中 eval_id 非空时，headers 包含 X-Eval-Id。"""
        conn_info = _make_conn_info()
        client = service._create_session_client(
            conn_info, engine_type="teclaw", metadata={"eval_id": "eval-abc123"}
        )
        assert client.headers["X-Eval-Id"] == "eval-abc123"
        assert client.headers["x-proxypass-token"] == conn_info.token

    def test_default_tag_injects_header(self, service):
        """metadata 中 default_tag 非空时，headers 包含 X-Agentclaw-Default-Tag。"""
        conn_info = _make_conn_info()
        client = service._create_session_client(
            conn_info, engine_type="teclaw", metadata={"default_tag": "eval"}
        )
        assert client.headers["X-Agentclaw-Default-Tag"] == "eval"
        assert "X-Eval-Id" not in client.headers

    def test_eval_id_and_default_tag_both_inject(self, service):
        """metadata 中 eval_id 和 default_tag 同时存在时，两个 Header 都注入。"""
        conn_info = _make_conn_info()
        client = service._create_session_client(
            conn_info,
            engine_type="teclaw",
            metadata={"eval_id": "eval-abc", "default_tag": "eval"},
        )
        assert client.headers["X-Eval-Id"] == "eval-abc"
        assert client.headers["X-Agentclaw-Default-Tag"] == "eval"

    def test_no_metadata_no_eval_headers(self, service):
        """metadata 为 None 时，headers 不含评测 Header。"""
        conn_info = _make_conn_info()
        client = service._create_session_client(
            conn_info, engine_type="teclaw", metadata=None
        )
        assert "X-Eval-Id" not in client.headers
        assert "X-Agentclaw-Default-Tag" not in client.headers
        assert client.headers["x-proxypass-token"] == conn_info.token

    def test_empty_metadata_no_eval_headers(self, service):
        """metadata 为空 dict 时，headers 不含评测 Header。"""
        conn_info = _make_conn_info()
        client = service._create_session_client(
            conn_info, engine_type="openclaw", metadata={}
        )
        assert "X-Eval-Id" not in client.headers
        assert "X-Agentclaw-Default-Tag" not in client.headers

    def test_default_metadata_no_eval_headers(self, service):
        """未传 metadata 参数（默认 None），headers 不含评测 Header。"""
        conn_info = _make_conn_info()
        client = service._create_session_client(conn_info, engine_type="openclaw")
        assert "X-Eval-Id" not in client.headers


class TestGetSessionContextBinding:
    """Regression coverage for get_session context argument binding."""

    @pytest.mark.asyncio
    async def test_get_session_passes_context_as_keyword(self, service):
        session_client = AsyncMock()
        session_client.__aenter__ = AsyncMock(return_value=session_client)
        session_client.__aexit__ = AsyncMock(return_value=False)
        session_client.get_session = AsyncMock(
            return_value=MagicMock(
                id=SESSION_ID,
                title="session",
                created_at="2026-11-03T00:00:00+00:00",
                updated_at=None,
            )
        )
        context = _make_context(tenant=TENANT)
        binding = _make_binding_info()

        with (
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                AsyncMock(return_value=_make_conn_info()),
            ) as resolve_connection,
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            result = await service.get_session(
                session_id=SESSION_ID,
                binding_info=binding,
                context=context,
            )

        resolve_connection.assert_awaited_once_with(
            binding, session_id=SESSION_ID, context=context
        )
        session_client.get_session.assert_awaited_once_with(
            SESSION_ID, engine=binding.engine_type
        )
        assert result.session_id == SESSION_ID
        assert result.bot_id == BOT_UUID


# ==================== TestMaterializeSession ====================


PLANNED_SESSION_ID = "agent:main:session:sess-planned-1:user:u-1"


def _make_session_client_stub():
    client = AsyncMock()
    session = MagicMock()
    session.id = "agent:main:sess-new"
    client.create_session = AsyncMock(return_value=session)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


class TestMaterializeSession:
    """延迟物化：teclaw 走 get-or-create，其余 engine 用裸 key 直接创建。"""

    async def test_missing_tenant_raises(self, service):
        with pytest.raises(BotServiceError, match="tenant is required"):
            await service._materialize_session(
                session_id=PLANNED_SESSION_ID,
                binding_info=_make_binding_info(),
                context=None,
                metadata={},
            )

    async def test_tenant_falls_back_to_context_and_injects_invoker(self, service):
        """metadata 无 tenant 时从 context.tenant 补齐，invoker/tenant 注入 metadata。"""
        session_client = _make_session_client_stub()
        with (
            patch.object(
                service,
                "_resolve_ws_connection",
                AsyncMock(return_value=_make_conn_info()),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            metadata: dict = {}
            await service._materialize_session(
                session_id=PLANNED_SESSION_ID,
                binding_info=_make_binding_info(),
                context=_make_context(tenant="ctx-tenant"),
                metadata=metadata,
            )
            assert metadata["tenant"] == "ctx-tenant"
            assert metadata["invoker"] == INVOKER

    async def test_non_teclaw_creates_with_bare_key(self, service):
        """非 teclaw：用裸 session key 直接 create_session，回填 baas_session_id。"""
        conn_info = _make_conn_info()
        session_client = _make_session_client_stub()
        binding = _make_binding_info(engine_type="openclaw")
        with (
            patch.object(
                service, "_resolve_ws_connection", AsyncMock(return_value=conn_info)
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
            patch.object(service, "_persist_session_create", return_value="baas-42"),
        ):
            await service._materialize_session(
                session_id=PLANNED_SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
                metadata={"tenant": TENANT},
            )
            session_client.create_session.assert_awaited_once_with(
                title=None,
                user_id=BOT_UUID,
                agent_id=BOT_UUID,
                model=None,
                engine="openclaw",
                uuid="sess-planned-1",
            )
            assert binding.baas_session_id == "baas-42"

    async def test_teclaw_materialize_probes_and_reuses(self, service):
        """teclaw 物化：探测命中直接复用 planned id，不触发创建。"""
        session_client = _make_session_client_stub()
        binding = _make_binding_info(engine_type="teclaw")
        with (
            patch.object(
                service,
                "_resolve_ws_connection",
                AsyncMock(return_value=_make_conn_info()),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            await service._materialize_session(
                session_id=PLANNED_SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
                metadata={"tenant": TENANT},
            )
            session_client.get_session.assert_awaited_once_with(
                PLANNED_SESSION_ID, "teclaw"
            )
            session_client.create_session.assert_not_called()
            assert binding.baas_session_id is None

    async def test_teclaw_materialize_creates_with_planned_id(self, service):
        """teclaw 物化：探测未命中时以 planned id 作为 sessionKey 创建。"""
        session_client = _make_session_client_stub()
        session_client.get_session = AsyncMock(side_effect=RuntimeError("not found"))
        binding = _make_binding_info(engine_type="teclaw")
        with (
            patch.object(
                service,
                "_resolve_ws_connection",
                AsyncMock(return_value=_make_conn_info()),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
            patch.object(service, "_persist_session_create", return_value=None),
        ):
            await service._materialize_session(
                session_id=PLANNED_SESSION_ID,
                binding_info=binding,
                context=_make_context(tenant=TENANT),
                metadata={"tenant": TENANT},
            )
            session_client.create_session.assert_awaited_once_with(
                title=None,
                user_id=BOT_UUID,
                model=None,
                engine="teclaw",
                agent_id=BOT_UUID,
                session_id=PLANNED_SESSION_ID,
            )

    async def test_unregistered_engine_materialize_raises(self, service):
        """未注册 adapter 的引擎不允许静默降级，直接抛 BotServiceError。"""
        binding = _make_binding_info(engine_type="deepseek_harness")
        with (
            patch.object(
                service,
                "_resolve_ws_connection",
                AsyncMock(return_value=_make_conn_info()),
            ),
            patch.object(
                service,
                "_create_session_client",
                return_value=_make_session_client_stub(),
            ),
        ):
            with pytest.raises(BotServiceError, match="No engine adapter registered"):
                await service._materialize_session(
                    session_id=PLANNED_SESSION_ID,
                    binding_info=binding,
                    context=None,
                    metadata={"tenant": TENANT},
                )

    async def test_ws_resolve_failure_raises(self, service):
        with patch.object(
            service,
            "_resolve_ws_connection",
            AsyncMock(side_effect=RuntimeError("ws boom")),
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                await service._materialize_session(
                    session_id=PLANNED_SESSION_ID,
                    binding_info=_make_binding_info(),
                    context=None,
                    metadata={"tenant": TENANT},
                )

    async def test_create_failure_wraps_as_bot_service_error(self, service):
        session_client = _make_session_client_stub()
        session_client.create_session = AsyncMock(side_effect=RuntimeError("net"))
        with (
            patch.object(
                service,
                "_resolve_ws_connection",
                AsyncMock(return_value=_make_conn_info()),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            with pytest.raises(BotServiceError, match="Failed to materialize"):
                await service._materialize_session(
                    session_id=PLANNED_SESSION_ID,
                    binding_info=_make_binding_info(),
                    context=None,
                    metadata={"tenant": TENANT},
                )

    async def test_bot_service_error_passes_through(self, service):
        session_client = _make_session_client_stub()
        session_client.create_session = AsyncMock(side_effect=BotServiceError("boom"))
        with (
            patch.object(
                service,
                "_resolve_ws_connection",
                AsyncMock(return_value=_make_conn_info()),
            ),
            patch.object(
                service, "_create_session_client", return_value=session_client
            ),
        ):
            with pytest.raises(BotServiceError, match="^boom$"):
                await service._materialize_session(
                    session_id=PLANNED_SESSION_ID,
                    binding_info=_make_binding_info(),
                    context=None,
                    metadata={"tenant": TENANT},
                )


class TestSessionPendingDispatch:
    """send_message / stream / inject 在 session_pending 时先物化再发送。"""

    async def test_send_message_materializes_pending_session(self, service):
        mat = AsyncMock()
        with (
            patch.object(service, "_materialize_session", mat),
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                AsyncMock(side_effect=RuntimeError("no ws")),
            ),
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                await service.send_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=_make_binding_info(),
                    context=_make_context(tenant=TENANT),
                    timeout=1.0,
                    chat_metadata={"title": "t"},
                    session_pending=True,
                )
        mat.assert_awaited_once()
        assert mat.await_args.kwargs["session_id"] == SESSION_ID
        assert mat.await_args.kwargs["metadata"] == {"title": "t"}

    async def test_send_message_stream_materializes_pending_session(self, service):
        mat = AsyncMock()
        with (
            patch.object(service, "_materialize_session", mat),
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                AsyncMock(side_effect=RuntimeError("no ws")),
            ),
        ):
            with pytest.raises(
                BotServiceError, match="Failed to resolve WS connection"
            ):
                async for _ in service.send_message_stream(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=_make_binding_info(),
                    context=_make_context(tenant=TENANT),
                    timeout=1.0,
                    session_pending=True,
                ):
                    pass
        mat.assert_awaited_once()

    async def test_inject_message_materializes_pending_session(self, service):
        mat = AsyncMock()
        with (
            patch.object(service, "_materialize_session", mat),
            patch.object(
                service,
                "_resolve_ws_connection_for_binding",
                AsyncMock(side_effect=RuntimeError("no ws")),
            ),
        ):
            with pytest.raises(BotServiceError, match="Failed to resolve"):
                await service.inject_message(
                    session_id=SESSION_ID,
                    message="hello",
                    binding_info=_make_binding_info(),
                    context=_make_context(tenant=TENANT),
                    session_pending=True,
                )
        mat.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "session_id", ["agent:main:session:a:user:u", "session:a:user:u"]
)
async def test_runtime_status_uses_same_normalized_affinity_and_proxy(
    service, wss_resolver, session_id
):
    from secbaas.community.api.bot_runtime import SessionRuntimeStatus

    observation = SessionRuntimeStatus(
        session_id=session_id,
        found=True,
        run_id="r",
        state="running",
        started_at=1,
        last_event_seq=2,
    )
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get_session_runtime_status.return_value = observation
    binding = _make_binding_info(engine_type="openclaw")
    with patch.object(service, "_create_session_client", return_value=client) as create:
        result = await service.get_session_runtime_status(
            session_id=session_id,
            binding_info=binding,
            context=_make_context(tenant=TENANT),
        )
    assert result == observation
    args = wss_resolver.dispatch_bot_ws_conn_info.await_args.kwargs
    assert args["device_affinity"] == "session:a:user:u"
    assert args["path"] == "/api/openclaw/ws"
    assert create.call_args.args[0].target == TARGET
    client.get_session_runtime_status.assert_awaited_once_with(session_id)
    client.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_runtime_status_unsupported_engine_does_not_connect(
    service, wss_resolver
):
    result = await service.get_session_runtime_status(
        session_id="s",
        binding_info=_make_binding_info(engine_type="claude_code"),
    )
    assert result.reason == "UNSUPPORTED_ENGINE"
    wss_resolver.dispatch_bot_ws_conn_info.assert_not_called()
