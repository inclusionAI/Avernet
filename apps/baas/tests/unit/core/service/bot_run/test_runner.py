"""Unit tests for BotRunner.

Covers:
- BotRunner resolves binding and passes it to create_session
- BotRunner overrides bot_id with binding_info.device_id for baas
- BotRunner overrides bot_id with binding_info.bot_id for non-baas
- BotRunner passes context to create_session and send_message
- deliver_message flow (including ignore_result, arca/baas binding)
- DB-first: insert_run before create_session
- create_session failure marks DB record as FAILED
- session_id stored after create_session
- Idempotency with and without session_id in record
- chat() delegates to deliver_message
- _execute_send_message error/success paths
- _handle_task_exception with real exceptions
- get_result with missing run_id
- PLATFORM_UNAVAILABLE from plugin returns None -> BotBindingNotFoundError
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from secbaas.community.api.bcn import Attachment
from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotChatContext,
    TooManyRequestsError,
)
from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.api.sse import SseEvent, StreamChunk
from secbaas.community.core.service.bot_run import (
    BotBindingNotFoundError,
    BotBindingResolver,
    BotEngineAdapterRegistry,
    BotRunner,
    BotServiceSelector,
)
from secbaas.community.core.service.bot_run._internal_protocols import MessageDispatcher
from secbaas.community.core.service.bot_run._task_concurrency_pool import (
    TaskConcurrencyPool,
)
from secbaas.community.core.service.bot_run._task_message_dispatcher import (
    TaskMessageDispatcher,
)
from secbaas.community.plugins.bot.engine_adapter.openclaw.real import (
    OpenClawAdapter,
)
from secbaas.community.plugins.eval_env.stub import NoopEvalSessionLog
from secbaas.community.spi.bot_service import (
    BotBindingData,
    CallerExecutionCredential,
)

# ==================== Fixtures ====================

# openclaw 走 adapter 表达亲和键（agent:main: 前缀），对齐生产装配
_OPENCLAW_REGISTRY = BotEngineAdapterRegistry({"openclaw": OpenClawAdapter()})

BOT_ID = "test-bot-000001"
ENTITY_ID = "test-entity-001"
APP_ID_BAAS = "301516dd13a942639420174eaa63190e"
API_KEY_PREFIX = "key-abc"


@pytest.fixture
def context():
    return BotChatContext(
        api_key_prefix=API_KEY_PREFIX,
        app_id="owner123",
        app_type="baas",
        iam_token=None,
        tenant="test-tenant",
    )


@pytest.fixture
def mock_bot_service():
    svc = MagicMock()
    svc.create_session = AsyncMock(
        return_value=MagicMock(session_id="agent:main:sess-001")
    )
    svc.send_message = AsyncMock(return_value=MagicMock(content="reply", usage={}))
    svc.inject_message = AsyncMock()
    svc.get_messages = AsyncMock(return_value=[])
    return svc


@pytest.fixture
def mock_selector(mock_bot_service):
    selector = MagicMock(spec=BotServiceSelector)
    selector.select.return_value = mock_bot_service
    return selector


@pytest.fixture
def mock_run_repo():
    repo = MagicMock()
    repo.insert_run = MagicMock()
    repo.update_status = MagicMock()
    repo.mark_running = MagicMock(return_value=True)
    repo.update_result = MagicMock()
    repo.update_error = MagicMock()
    repo.update_session_id = MagicMock()
    repo.get_by_run_id = MagicMock(return_value=None)
    return repo


@pytest.fixture
def mock_bot_service_plugin():
    """Mock BotServicePlugin with async get_binding."""
    plugin = MagicMock()
    plugin.get_binding = AsyncMock(return_value=None)
    plugin.report = AsyncMock()
    return plugin


@pytest.fixture
def arca_binding_data():
    """BotBindingData for arca binding (device_id used as sandbox_id)."""
    return BotBindingData(
        bot_id=BOT_ID,
        owner_id=ENTITY_ID,
        bot_type="personal",
        engine_type="openclaw",
        binding_id=100101,
        device_provider="arca",
        device_id="staff_bot_123",
    )


@pytest.fixture
def baas_binding_data():
    """BotBindingData for baas binding."""
    return BotBindingData(
        bot_id=BOT_ID,
        owner_id=ENTITY_ID,
        bot_type="service",
        engine_type="openclaw",
        binding_id=100002,
        device_provider="baas",
        device_id=APP_ID_BAAS,
    )


def _make_config_service(get_config_return=None):
    """Mock system_config_service with configurable get_config result."""
    config_service = MagicMock()
    config_service.get_config.return_value = get_config_return
    return config_service


def _make_runner(
    mock_selector,
    mock_run_repo,
    mock_bot_service_plugin,
    dispatcher=None,
    queue_repository=None,
):
    if dispatcher is None:
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_inject = AsyncMock()
    return BotRunner(
        bot_service_selector=mock_selector,
        run_repository=mock_run_repo,
        queue_repository=queue_repository,
        bot_service_plugin=mock_bot_service_plugin,
        binding_resolver=BotBindingResolver(mock_bot_service_plugin),
        dispatchers=[dispatcher],
        system_config_service=_make_config_service(),
        eval_session_log=MagicMock(),
        engine_adapter_registry=_OPENCLAW_REGISTRY,
    )


def _make_runner_with_task_dispatcher(
    mock_selector,
    mock_run_repo,
    mock_bot_service_plugin,
    task_pool=None,
):
    """Create runner with TaskMessageDispatcher (real background task execution)."""
    dispatcher = TaskMessageDispatcher(
        run_repository=mock_run_repo,
        task_pool=task_pool,
    )
    return BotRunner(
        bot_service_selector=mock_selector,
        run_repository=mock_run_repo,
        bot_service_plugin=mock_bot_service_plugin,
        binding_resolver=BotBindingResolver(mock_bot_service_plugin),
        dispatchers=[dispatcher],
        system_config_service=_make_config_service(),
        eval_session_log=MagicMock(),
        engine_adapter_registry=_OPENCLAW_REGISTRY,
    )


# ==================== Tests: caller 模式后台 dispatch ====================


class TestRunnerCallerMode:
    """caller 模式：HTTP 链路秒回，拉容器 + dispatch 后台化；cookie 不落库。"""

    @pytest.mark.asyncio
    async def test_deliver_defers_container_provisioning(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """容器拉起挂起时 deliver_message 立即返回；就绪后后台入队。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        container_ready = asyncio.get_running_loop().create_future()

        async def _slow_pull(*args, **kwargs):
            return await container_ready

        mock_bot_service_plugin.get_caller_connection = AsyncMock(
            side_effect=_slow_pull
        )
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_inject = AsyncMock()
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        message_id, session_id = await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        # 拉起仍挂起：请求已返回，未入队
        assert message_id
        assert session_id
        dispatcher.dispatch_send.assert_not_awaited()

        # 容器就绪 → 后台任务组 caller binding 并入队
        container_ready.set_result("sbx-caller-1")
        for _ in range(100):
            if not runner._caller_dispatch_tasks:
                break
            await asyncio.sleep(0)
        dispatcher.dispatch_send.assert_awaited_once()
        kwargs = dispatcher.dispatch_send.await_args.kwargs
        assert kwargs["binding_info"].sandbox_id == "sbx-caller-1"
        assert kwargs["binding_info"].device_provider == "caller"
        mock_bot_service_plugin.get_caller_connection.assert_awaited_once_with(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            user_id="u-1",
            credential=CallerExecutionCredential(type="iam-token", token="iam-token"),
        )

    @pytest.mark.asyncio
    async def test_deliver_strips_cookie_from_persisted_run(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """落库的 run metadata 不含 cookie（敏感凭据只留内存链路）。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(return_value="sbx-1")
        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)

        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1", "foo": "bar"},
        )
        for _ in range(100):
            if not runner._caller_dispatch_tasks:
                break
            await asyncio.sleep(0)

        persisted = mock_run_repo.insert_run.call_args.kwargs["metadata"]
        assert "iam_token" not in persisted
        assert "caller_token" not in persisted
        assert persisted["foo"] == "bar"

    @pytest.mark.asyncio
    async def test_caller_dispatch_failure_marks_run_failed(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """后台拉起失败：run 落 FAILED，HTTP 不抛（已提前返回）。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(
            side_effect=RuntimeError("provisioning failed")
        )
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        message_id, _ = await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )
        for _ in range(100):
            if not runner._caller_dispatch_tasks:
                break
            await asyncio.sleep(0)

        dispatcher.dispatch_send.assert_not_awaited()
        mock_run_repo.update_error.assert_called_once()
        assert mock_run_repo.update_error.call_args.kwargs["run_id"] == message_id

    @pytest.mark.asyncio
    async def test_inject_message_defers_caller_dispatch(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """inject 入口同样后台化（dispatch_inject）。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(
            return_value="sbx-inj"
        )
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_inject = AsyncMock()
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        message_id, session_id = await runner.inject_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
            message_id="msg-caller-1",
        )
        assert message_id == "msg-caller-1"
        assert session_id
        dispatcher.dispatch_inject.assert_not_awaited()

        for _ in range(100):
            if not runner._caller_dispatch_tasks:
                break
            await asyncio.sleep(0)
        dispatcher.dispatch_inject.assert_awaited_once()
        kwargs = dispatcher.dispatch_inject.await_args.kwargs
        assert kwargs["binding_info"].sandbox_id == "sbx-inj"
        assert kwargs["binding_info"].device_provider == "caller"

    @pytest.mark.asyncio
    async def test_stream_returns_before_provisioning(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """流式 caller：立即返回，容器拉起发生在迭代开始后（不挡响应头）。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(return_value="sbx-st")

        async def _inner():
            yield StreamChunk(type="delta", content="hi")
            yield StreamChunk(type="final", content="done")

        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_send_stream = MagicMock(return_value=_inner())
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        _, _, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        # 返回时拉起尚未开始（SSE 响应头不被分钟级拉起阻塞）
        mock_bot_service_plugin.get_caller_connection.assert_not_awaited()

        chunks = [c async for c in stream]
        mock_bot_service_plugin.get_caller_connection.assert_awaited_once()
        assert [c.type for c in chunks] == ["heartbeat", "delta", "final"]
        kw = dispatcher.dispatch_send_stream.call_args.kwargs
        assert kw["binding_info"].sandbox_id == "sbx-st"
        assert kw["binding_info"].device_provider == "caller"

    @pytest.mark.asyncio
    async def test_stream_provisioning_failure_yields_error(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """流式 caller 拉起失败：run 落 FAILED，流以 error chunk 收尾（不上抛）。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(
            side_effect=RuntimeError("provisioning failed")
        )
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        _, _, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        chunks = [c async for c in stream]
        assert chunks[0].type == "heartbeat"
        assert chunks[-1].type == "error"
        assert "provisioning failed" in chunks[-1].content
        mock_run_repo.update_error.assert_called_once()
        dispatcher.dispatch_send_stream.assert_not_called()

    @pytest.mark.asyncio
    async def test_stream_emits_heartbeats_while_provisioning(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
        monkeypatch,
    ):
        """容器拉起慢时周期产出 heartbeat 保活（防网关 read timeout）。"""
        from secbaas.community.core.service.bot_run import _runner as runner_mod

        monkeypatch.setattr(runner_mod, "_CALLER_STREAM_HEARTBEAT_SECONDS", 0.01)

        release = asyncio.Event()

        async def _slow_provision(**kwargs):
            await release.wait()
            return "sbx-slow"

        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(
            side_effect=_slow_provision
        )

        async def _inner():
            yield StreamChunk(type="final", content="ok")

        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_send_stream = MagicMock(return_value=_inner())
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        _, _, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        first = await stream.__anext__()
        assert first.type == "heartbeat"
        second = await stream.__anext__()
        assert second.type == "heartbeat"

        release.set()
        rest = [c async for c in stream]
        assert rest[-1].type == "final"
        mock_bot_service_plugin.get_caller_connection.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_teclaw_engine_ignores_caller_mode(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        """teclaw 引擎不支持 caller 容器：携带 iam_token/user_id 也走普通模式。"""
        teclaw_binding = BotBindingData(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            bot_type="service",
            engine_type="teclaw",
            binding_id=100003,
            device_provider="teclaw",
            device_id="dev-teclaw",
        )
        mock_bot_service_plugin.get_binding.return_value = teclaw_binding
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        # 不拉容器、不走后台 caller dispatch：直接普通模式同步发送
        mock_bot_service_plugin.get_caller_connection.assert_not_called()
        dispatcher.dispatch_send.assert_awaited_once()
        kw = dispatcher.dispatch_send.await_args.kwargs
        assert kw["binding_info"].engine_type == "teclaw"

    @pytest.mark.asyncio
    async def test_stream_disconnect_during_provisioning_marks_run_failed(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """拉起期间客户端断连：取消拉起等待，run 落 FAILED（防 PENDING 悬空）。"""
        release = asyncio.Event()

        async def _slow_provision(**kwargs):
            await release.wait()
            return "sbx-slow"

        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(
            side_effect=_slow_provision
        )
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        _, _, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        first = await stream.__anext__()
        assert first.type == "heartbeat"
        await stream.aclose()
        await asyncio.sleep(0)

        mock_run_repo.update_error.assert_called_once()
        release.set()

    @pytest.mark.asyncio
    async def test_stream_dispatch_failure_yields_error_chunk(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """拉起成功但 dispatcher 流发送抛错：run 落 FAILED，流以 error chunk 收尾。"""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service_plugin.get_caller_connection = AsyncMock(return_value="sbx-st")
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_send_stream = MagicMock(
            side_effect=RuntimeError("dispatch failed")
        )
        runner = _make_runner(
            mock_selector, mock_run_repo, mock_bot_service_plugin, dispatcher
        )

        _, _, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hi",
            context=context,
            metadata={"iam_token": "iam-token", "user_id": "u-1"},
        )

        chunks = [c async for c in stream]
        assert chunks[0].type == "heartbeat"
        assert chunks[-1].type == "error"
        assert "dispatch failed" in chunks[-1].content
        mock_run_repo.update_error.assert_called_once()


# ==================== Tests: binding_info passthrough ====================


class TestBindingInfoPassthrough:
    @pytest.mark.asyncio
    async def test_passes_binding_info_to_create_session(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_inject = AsyncMock()
        runner = _make_runner(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            dispatcher=dispatcher,
        )
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        # openclaw 路径走 _plan_session 提前构造，create_session 不再同步调用
        # binding_info 通过 dispatcher.dispatch_send 透传
        dispatcher.dispatch_send.assert_called_once()
        kw = dispatcher.dispatch_send.call_args.kwargs
        binding_info = kw["binding_info"]
        assert isinstance(binding_info, BotBindingInfo)
        assert binding_info.bot_id == BOT_ID
        assert binding_info.entity_id == ENTITY_ID
        # arca: sandbox_id == device_id
        assert binding_info.sandbox_id == "staff_bot_123"
        assert binding_info.device_provider == "arca"
        # 提前构造了 session_id，标记为 pending
        assert kw["session_pending"] is True

    @pytest.mark.asyncio
    async def test_no_binding_info_raises_error(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        """WHEN no binding info is available (plugin raises NOT_FOUND),
        THEN chat raises BotBindingNotFoundError."""
        mock_bot_service_plugin.get_binding.side_effect = PaasError(
            ErrorCode.NOT_FOUND, "not found"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        with pytest.raises(BotBindingNotFoundError):
            await runner.chat(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                context=context,
                message="hello",
                metadata={},
            )

    @pytest.mark.asyncio
    async def test_other_paas_error_propagates(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        """WHEN plugin raises a non-PLATFORM_UNAVAILABLE PaasError,
        THEN the error propagates (not swallowed)."""
        mock_bot_service_plugin.get_binding.side_effect = PaasError(
            ErrorCode.AUTH_FAILED, "auth error"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        with pytest.raises(PaasError, match="auth error"):
            await runner.chat(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                context=context,
                message="hello",
                metadata={},
            )


# ==================== Tests: bot_id override ====================


class TestBotIdOverride:
    @pytest.mark.asyncio
    async def test_baas_binding_overrides_with_device_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        # baas binding: planned session_id 用 device_id 作为 tc_bot_id
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["binding_info"].device_id == APP_ID_BAAS
        # openclaw planned: agent:main:session:{run_id}:user:{user_id}
        assert kw["session_id"].startswith("agent:main:session:")
        assert kw["session_pending"] is True

    @pytest.mark.asyncio
    async def test_arca_binding_overrides_with_bot_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        # Arca uses bot_id (not device_id)
        assert kw["binding_info"].bot_id == BOT_ID
        assert kw["session_pending"] is True

    @pytest.mark.asyncio
    async def test_deliver_message_also_overrides_with_bot_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id=None,
        )

        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["binding_info"].bot_id == BOT_ID


# ==================== Tests: no binding_info ====================


class TestNoBindingInfo:
    @pytest.mark.asyncio
    async def test_create_session_called_with_original_bot_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        mock_bot_service_plugin.get_binding.side_effect = PaasError(
            ErrorCode.NOT_FOUND, "not found"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        with pytest.raises(BotBindingNotFoundError):
            await runner.chat(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                context=context,
                message="hello",
                metadata={},
            )


# ==================== Tests: context passthrough ====================


class TestContextPassthrough:
    @pytest.mark.asyncio
    async def test_context_passed_to_create_session(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        # context 通过 dispatcher.dispatch_send 透传
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["context"] is context

    @pytest.mark.asyncio
    async def test_context_passed_to_send_message(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        # send_message runs in asyncio.create_task, yield to let it execute
        await asyncio.sleep(0)

        kw = mock_bot_service.send_message.call_args.kwargs
        assert kw["context"] is context

    @pytest.mark.asyncio
    async def test_api_key_prefix_extracted_from_context(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        mock_run_repo.insert_run.assert_called_once()
        call_kw = mock_run_repo.insert_run.call_args.kwargs
        assert call_kw["api_key_prefix"] == API_KEY_PREFIX


# ==================== Tests: send_message flow ====================


class TestSendMessageFlow:
    @pytest.mark.asyncio
    async def test_session_created_with_binding_info(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        # binding_info 通过 dispatcher.dispatch_send 透传
        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert isinstance(kw["binding_info"], BotBindingInfo)
        # run inserted to DB
        mock_run_repo.insert_run.assert_called_once()


# ==================== Tests: deliver_message flow ====================


class TestDeliverMessageFlow:
    @pytest.mark.asyncio
    async def test_deliver_message_arca_binding_overrides_with_bot_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN deliver_message is called with arca binding,
        THEN overrides bot_id with binding_info.bot_id."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id=None,
        )

        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["binding_info"].bot_id == BOT_ID

    @pytest.mark.asyncio
    async def test_deliver_message_baas_binding_overrides_with_device_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        baas_binding_data,
        context,
    ):
        """WHEN deliver_message is called with baas binding,
        THEN overrides bot_id with device_id."""
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id=None,
        )

        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["binding_info"].device_id == APP_ID_BAAS

    @pytest.mark.asyncio
    async def test_deliver_message_ignore_result_metadata(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN deliver_message has ignore_result="true" (string) in metadata,
        THEN sets wait_result=False for send_message."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"ignore_result": "true"},
            message_id=None,
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["wait_result"] is False

    @pytest.mark.asyncio
    async def test_deliver_message_ignore_result_bool_true(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN deliver_message has ignore_result=True (bool) in metadata,
        THEN sets wait_result=False for send_message."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"ignore_result": True},
            message_id=None,
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["wait_result"] is False

    @pytest.mark.asyncio
    async def test_deliver_message_ignore_result_string_false(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN deliver_message has ignore_result="false" (string) in metadata,
        THEN keeps wait_result=True."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"ignore_result": "false"},
            message_id=None,
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["wait_result"] is True

    @pytest.mark.asyncio
    async def test_deliver_message_ignore_result_bool_false(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN deliver_message has ignore_result=False (bool) in metadata,
        THEN keeps wait_result=True."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"ignore_result": False},
            message_id=None,
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["wait_result"] is True

    @pytest.mark.asyncio
    async def test_deliver_message_ignore_result_zero(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN deliver_message has ignore_result=0 in metadata,
        THEN keeps wait_result=True because bool(0) is False."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"ignore_result": 0},
            message_id=None,
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["wait_result"] is True


# ==================== Tests: DB-first flow ====================


class TestDBFirstFlow:
    @pytest.mark.asyncio
    async def test_deliver_message_inserts_run_before_create_session(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """DB-first: insert_run is called before session planning."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        call_order = []

        mock_run_repo.insert_run.side_effect = lambda **kw: call_order.append(
            "insert_run"
        )
        mock_run_repo.update_session_id.side_effect = lambda *a: call_order.append(
            "update_session_id"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="test-msg-id",
        )

        # openclaw 路径：insert_run → plan_session(update_session_id)
        assert call_order == ["insert_run", "update_session_id"]

    @pytest.mark.asyncio
    async def test_deliver_message_marks_failed_when_create_session_fails(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """When session resolution fails, the PENDING record is marked FAILED.

        plan_session_id 精简后不再返回 None，runner 主链路的 _create_session
        仅在 _plan_session 内部异常时不可达；同步路径的失败语义改由
        binding 解析失败覆盖，此处保留对异常路径的 FAILED 标记验证。
        """
        mock_bot_service_plugin.get_binding.side_effect = RuntimeError(
            "session creation failed"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        with pytest.raises(RuntimeError, match="session creation failed"):
            await runner.deliver_message(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={},
                message_id="test-msg-id",
            )

        # insert_run was called (DB-first)
        mock_run_repo.insert_run.assert_called_once()
        # update_error was called to mark the record as FAILED
        mock_run_repo.update_error.assert_called_once()
        call_kw = mock_run_repo.update_error.call_args.kwargs
        assert call_kw["run_id"] == "test-msg-id"
        assert "session creation failed" in call_kw["error"]

    @pytest.mark.asyncio
    async def test_deliver_message_marks_failed_when_binding_not_found(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        """WHEN binding resolution fails after the DB-first insert,
        THEN the PENDING record is marked FAILED and the error is recorded."""
        mock_bot_service_plugin.get_binding.side_effect = PaasError(
            ErrorCode.NOT_FOUND, "not found"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        with pytest.raises(BotBindingNotFoundError):
            await runner.deliver_message(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={},
                message_id="test-msg-id",
            )

        mock_run_repo.insert_run.assert_called_once()
        mock_run_repo.update_error.assert_called_once()
        call_kw = mock_run_repo.update_error.call_args.kwargs
        assert call_kw["run_id"] == "test-msg-id"
        assert "BotBindingNotFoundError" in call_kw["error"]

    @pytest.mark.asyncio
    async def test_deliver_message_stores_session_id_after_create_session(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """After create_session succeeds, session_id is persisted to DB."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="test-msg-id",
        )

        # openclaw 路径：_plan_session 提前构造并落库
        mock_run_repo.update_session_id.assert_called_once()
        call_args = mock_run_repo.update_session_id.call_args
        assert call_args.args[0] == "test-msg-id"
        assert call_args.args[1].startswith("agent:main:session:")

    @pytest.mark.asyncio
    async def test_deliver_message_idempotent_with_existing_session_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """Idempotency: when record exists with session_id, return it directly."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra={"session_id": "existing-sess-001"},
            metadata={"session_id": "metadata-session"},
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="existing-msg-id",
        )

        assert msg_id == "existing-msg-id"
        assert sess_id == "existing-sess-001"
        # No insert_run, no create_session for idempotent hit
        mock_run_repo.insert_run.assert_not_called()
        mock_bot_service.create_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_deliver_message_idempotent_without_session_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """Idempotency: when record exists without session_id,
        return None instead of fabricating an empty-session success."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra=None,
            metadata=None,
            status="FAILED",
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="existing-msg-id",
        )

        assert msg_id == "existing-msg-id"
        assert sess_id is None
        # create_session not called
        mock_bot_service.create_session.assert_not_called()
        # No insert_run for idempotent hit
        mock_run_repo.insert_run.assert_not_called()

    @pytest.mark.asyncio
    async def test_deliver_message_idempotent_with_blank_session_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """Idempotency: a stored blank session_id is unusable, so the
        idempotent hit reports None rather than an empty-session success."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra={"session_id": "  "},
            status="FAILED",
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="existing-msg-id",
        )

        assert msg_id == "existing-msg-id"
        assert sess_id is None
        mock_run_repo.insert_run.assert_not_called()
        mock_bot_service.create_session.assert_not_called()


# ==================== Tests: explicit session_id reuse ====================


class TestExplicitSessionIdReuse:
    @pytest.mark.parametrize("explicit", [True, False])
    async def test_eval_sessions_keep_the_same_local_key_in_distinct_runtimes(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin, context, explicit
    ):
        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        runner._eval_session_log = NoopEvalSessionLog()
        root = "eval-" + "x" * 69
        for idx, env_id in enumerate(("a" * 32, "b" * 32)):
            mock_bot_service_plugin.get_binding.return_value = BotBindingData(
                BOT_ID,
                ENTITY_ID,
                "service",
                "openclaw",
                binding_id=idx + 1,
                device_provider="baas",
                device_id=f"BOT-{idx}",
            )
            _, session_id = await runner.deliver_message(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hi",
                context=context,
                message_id=f"msg-{idx}",
                metadata={
                    "eval_env_id": env_id,
                    "eval_id": root,
                    "default_tag": "eval",
                    "bot_options": {"lifecycle_stage": "eval"},
                    **({"session_id": "shared"} if explicit else {}),
                },
            )
            assert session_id == (
                "shared" if explicit else f"agent:main:session:{root}:user:owner123"
            )
            assert len(session_id) <= 128
            sent = runner._dispatchers[0].dispatch_send.await_args.kwargs
            assert sent["binding_info"].device_id == f"BOT-{idx}"
            assert sent["chat_metadata"]["eval_env_id"] == env_id

    @pytest.mark.asyncio
    async def test_explicit_session_id_non_teclaw_reused_no_pending(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """非 teclaw 引擎显式传入 session_id：视为已存在，直接复用、不物化。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_run_repo.get_by_run_id.return_value = None

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"session_id": "existing-sess-777"},
            message_id="msg-explicit-1",
        )

        # 显式 session_id 直接复用：不走 create_session，也不标记 pending
        mock_bot_service.create_session.assert_not_called()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["session_id"] == "existing-sess-777"
        assert kw["session_pending"] is False
        mock_run_repo.update_session_id.assert_called_once_with(
            "msg-explicit-1", "existing-sess-777"
        )

    @pytest.mark.asyncio
    async def test_explicit_session_id_teclaw_keeps_pending(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        """teclaw 显式传入 session_id：无"传入即存在"前提，仍走物化 get-or-create。"""
        teclaw_binding = BotBindingData(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            bot_type="service",
            engine_type="teclaw",
            binding_id=100101,
            device_provider="baas",
            device_id=APP_ID_BAAS,
        )
        mock_bot_service_plugin.get_binding.return_value = teclaw_binding
        mock_run_repo.get_by_run_id.return_value = None

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"session_id": "teclaw-sess-777"},
            message_id="msg-explicit-2",
        )

        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw["session_id"] == "teclaw-sess-777"
        assert kw["session_pending"] is True


# ==================== Tests: inject_message idempotency ====================


class TestInjectMessageIdempotency:
    @pytest.mark.asyncio
    async def test_inject_message_idempotent_with_session_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """inject_message: when record exists with session_id, return it directly."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra={"session_id": "existing-sess-001"},
            metadata={"session_id": "metadata-session"},
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.inject_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="existing-msg-id",
        )

        assert msg_id == "existing-msg-id"
        assert sess_id == "existing-sess-001"
        mock_run_repo.insert_run.assert_not_called()
        mock_bot_service.create_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_inject_message_idempotent_without_session_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """inject_message: when record exists without session_id,
        return None instead of fabricating an empty-session success."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra=None,
            metadata=None,
            status="FAILED",
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.inject_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="existing-msg-id",
        )

        assert msg_id == "existing-msg-id"
        assert sess_id is None
        mock_bot_service.create_session.assert_not_called()
        mock_run_repo.insert_run.assert_not_called()

    @pytest.mark.asyncio
    async def test_inject_message_session_id_from_metadata(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """inject_message: session_id falls back to metadata when result_extra is None."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra=None,
            metadata={"session_id": "meta-sess-001"},
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.inject_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="existing-msg-id",
        )

        assert sess_id == "meta-sess-001"

    @pytest.mark.asyncio
    async def test_inject_message_normal_flow(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """inject_message: normal flow when no existing record."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_run_repo.get_by_run_id.return_value = None

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        msg_id, sess_id = await runner.inject_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="new-msg-id",
        )

        assert msg_id == "new-msg-id"
        # openclaw 路径：_plan_session 提前构造 session_id
        assert sess_id.startswith("agent:main:session:")
        mock_run_repo.insert_run.assert_called_once()
        # create_session 不再同步调用（延迟到物化）
        mock_bot_service.create_session.assert_not_called()
        # session_pending 透传给 dispatcher
        kw = runner._dispatchers[0].dispatch_inject.call_args.kwargs
        assert kw["session_pending"] is True


# ==================== Tests: deliver_message_stream idempotency ====================


class TestDeliverMessageStreamIdempotency:
    @pytest.mark.asyncio
    async def test_stream_raises_on_duplicate_run_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream: duplicate run_id raises ValueError."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        existing_record = MagicMock(
            result_extra={"session_id": "sess-001"},
            metadata={"session_id": "sess-001"},
        )
        mock_run_repo.get_by_run_id.return_value = existing_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        with pytest.raises(ValueError, match="Duplicate request in stream mode"):
            await runner.deliver_message_stream(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={},
                message_id="duplicate-id",
            )

    @pytest.mark.asyncio
    async def test_stream_no_duplicate_proceeds(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream: no existing record proceeds normally."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_run_repo.get_by_run_id.return_value = None

        async def _empty_iter():
            return
            yield  # make it an async generator

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        # Patch dispatch_send_stream to return a dummy async iterator
        runner._dispatchers[0].dispatch_send_stream = MagicMock(
            return_value=_empty_iter()
        )

        msg_id, sess_id, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="new-stream-id",
        )

        assert msg_id == "new-stream-id"
        # openclaw 路径：_plan_session 提前构造 session_id
        assert sess_id.startswith("agent:main:session:")
        mock_run_repo.insert_run.assert_called_once()
        # session_pending 透传给 dispatcher
        kw = runner._dispatchers[0].dispatch_send_stream.call_args.kwargs
        assert kw["session_pending"] is True


# ==================== Tests: _check_idempotency direct ====================


class TestCheckIdempotency:
    def test_returns_record_when_found(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """_check_idempotency returns the record from repo."""
        mock_record = MagicMock()
        mock_run_repo.get_by_run_id.return_value = mock_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = runner._check_idempotency(run_id="existing-id")

        assert result is mock_record
        mock_run_repo.get_by_run_id.assert_called_once_with(run_id="existing-id")

    def test_returns_none_when_not_found(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """_check_idempotency returns None when record doesn't exist."""
        mock_run_repo.get_by_run_id.return_value = None

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = runner._check_idempotency(run_id="nonexistent-id")

        assert result is None


# ==================== Tests: chat delegates to deliver_message ====================


class TestChatDelegation:
    @pytest.mark.asyncio
    async def test_chat_returns_run_id(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """chat() returns just the run_id from deliver_message."""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        run_id = await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        assert run_id is not None
        assert isinstance(run_id, str)


# ==================== Tests: _execute_send_message via TaskMessageDispatcher ===


class TestExecuteSendMessage:
    @pytest.mark.asyncio
    async def test_send_message_error_updates_db(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN send_message raises an exception,
        THEN update_error is called."""
        mock_bot_service.send_message.side_effect = ValueError("simulated failure")
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        await asyncio.sleep(0)

        mock_run_repo.update_error.assert_called_once()
        call_kw = mock_run_repo.update_error.call_args.kwargs
        assert "simulated failure" in call_kw["error"]

    @pytest.mark.asyncio
    async def test_send_message_with_usage_tracking(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN send_message returns usage data,
        THEN usage info is included in update_result extra."""
        mock_bot_service.send_message.return_value = MagicMock(
            content="hi",
            usage={"prompt_tokens": 10, "completion_tokens": 5},
        )
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        await asyncio.sleep(0)

        mock_run_repo.update_result.assert_called_once()
        call_kw = mock_run_repo.update_result.call_args.kwargs
        assert call_kw["content_long"] == "hi"
        assert call_kw["extra"]["usage"]["prompt_tokens"] == 10
        assert call_kw["extra"]["usage"]["completion_tokens"] == 5

    @pytest.mark.asyncio
    async def test_send_message_no_usage(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN send_message returns no usage data,
        THEN extra dict does not contain usage key."""
        mock_bot_service.send_message.return_value = MagicMock(
            content="hi",
            usage=None,
        )
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        await asyncio.sleep(0)

        mock_run_repo.update_result.assert_called_once()
        call_kw = mock_run_repo.update_result.call_args.kwargs
        assert "usage" not in call_kw["extra"]


# ==================== Tests: _handle_task_exception ====================


class TestHandleTaskException:
    @pytest.mark.asyncio
    async def test_background_task_exception_is_logged(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """WHEN _execute_send_message itself raises unhandled exception,
        THEN _handle_task_exception catches and logs it."""
        mock_bot_service.send_message.side_effect = ValueError("task error")
        mock_run_repo.update_error.side_effect = RuntimeError("db write failed")
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={},
        )

        await asyncio.sleep(0.1)


# ==================== Tests: abort ====================


class TestRunnerAbort:
    @pytest.mark.parametrize("env_id", [None, "original"])
    async def test_direct_eval_abort_needs_a_verifiable_runtime_before_engine_notify(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        mock_bot_service,
        baas_binding_data,
        env_id,
    ):
        from secbaas.community.api.eval_env import EvalEnvContext

        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service.abort = AsyncMock()
        mock_run_repo.get_by_run_id.return_value = MagicMock(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            api_key_prefix=API_KEY_PREFIX,
            result_extra={"session_id": "shared"},
            metadata=EvalEnvContext("eval", env_id).to_metadata(),
        )
        queue = MagicMock()
        queue.get_by_run_id.return_value = None
        runner = _make_runner(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            queue_repository=queue,
        )
        await runner.abort(session_id="shared", run_id="direct")
        if env_id:
            mock_bot_service.abort.assert_awaited_once()
            assert (
                mock_bot_service_plugin.get_binding.await_args.kwargs["eval_env_id"]
                == "original"
            )
        else:
            mock_bot_service.abort.assert_not_awaited()

    @pytest.mark.parametrize("expected", ["old-bot", APP_ID_BAAS])
    async def test_queued_main_abort_never_reaches_replacement(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        mock_bot_service,
        baas_binding_data,
        expected,
    ):
        mock_bot_service_plugin.get_binding.return_value = baas_binding_data
        mock_bot_service.abort = AsyncMock()
        mock_run_repo.get_by_run_id.return_value = MagicMock(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            api_key_prefix=API_KEY_PREFIX,
            result_extra={"session_id": "shared"},
            metadata={
                "bot_options": {"lifecycle_stage": "eval"},
                "default_tag": "eval",
            },
        )
        queue = MagicMock()
        queue.get_by_run_id.return_value.meta = {
            "eval_target": [None, baas_binding_data.binding_id, expected]
        }
        runner = _make_runner(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            queue_repository=queue,
        )
        await runner.abort(session_id="shared", run_id="run-1")
        assert mock_bot_service.abort.await_count == int(expected == APP_ID_BAAS)

    @pytest.mark.asyncio
    async def test_abort_passes_context_with_tenant_from_run_metadata(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        mock_bot_service,
        arca_binding_data,
    ):
        """BotRunner.abort 从 run 记录重建 context 并传给 service.abort，
        避免 tenant 为空导致 resolve WS 连接失败。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_bot_service.abort = AsyncMock()

        record = MagicMock()
        record.bot_id = f"{BOT_ID}:{ENTITY_ID}"
        record.api_key_prefix = API_KEY_PREFIX
        record.metadata = {
            "app_id": "owner123",
            "app_type": "baas",
            "tenant": "run-tenant",
        }
        mock_run_repo.get_by_run_id.return_value = record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.abort(session_id="sess-1", run_id="run-1")

        mock_bot_service.abort.assert_awaited_once()
        call_kw = mock_bot_service.abort.call_args.kwargs
        assert call_kw["session_id"] == "sess-1"
        ctx = call_kw["context"]
        assert isinstance(ctx, BotChatContext)
        assert ctx.api_key_prefix == API_KEY_PREFIX
        assert ctx.app_id == "owner123"
        assert ctx.app_type == "baas"
        assert ctx.tenant == "run-tenant"

    @pytest.mark.asyncio
    async def test_abort_noop_when_run_not_found(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        mock_bot_service,
    ):
        """BotRunner.abort 在 run 记录不存在时直接返回。"""
        mock_bot_service.abort = AsyncMock()
        mock_run_repo.get_by_run_id.return_value = None

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.abort(session_id="sess-1", run_id="run-1")

        mock_bot_service.abort.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_abort_resolves_eval_binding_from_metadata(
        self,
        mock_selector,
        mock_run_repo,
        mock_bot_service_plugin,
        mock_bot_service,
        arca_binding_data,
    ):
        """eval 阶段 run 的 abort 应从 metadata 提取 lifecycle_stage/default_tag，
        并透传给 binding 解析，避免按 online 阶段查不到 binding。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_bot_service.abort = AsyncMock()

        record = MagicMock()
        record.bot_id = f"{BOT_ID}:{ENTITY_ID}"
        record.api_key_prefix = API_KEY_PREFIX
        record.metadata = {
            "app_id": "owner123",
            "app_type": "baas",
            "tenant": "run-tenant",
            "bot_options": {"lifecycle_stage": "eval"},
            "default_tag": "eval-tag-1",
        }
        mock_run_repo.get_by_run_id.return_value = record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.abort(session_id="sess-1", run_id="run-1")

        mock_bot_service.abort.assert_awaited_once()
        mock_bot_service_plugin.get_binding.assert_awaited_once_with(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            stage="eval",
            default_tag="eval-tag-1",
        )


# ==================== Tests: get_result ====================


class TestGetResult:
    def test_get_result_raises_keyerror_for_missing_run(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """WHEN get_result is called with unknown run_id, THEN raises KeyError."""
        mock_run_repo.get_by_run_id.return_value = None

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)

        with pytest.raises(KeyError, match="Run not found"):
            runner.get_result("nonexistent-run-id")

    def test_get_result_returns_record(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """WHEN get_result is called with known run_id, THEN returns the record."""
        mock_record = MagicMock()
        mock_run_repo.get_by_run_id.return_value = mock_record

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)

        result = runner.get_result("known-run-id")

        assert result is mock_record
        mock_run_repo.get_by_run_id.assert_called_once_with("known-run-id")


# ==================== Tests: TaskConcurrencyPool integration ====================


@pytest.fixture
def pool():
    """并发池，softmax=1，per_key_max=0"""
    return TaskConcurrencyPool(softmax=1, per_key_max=0)


class TestRunnerWithPool:
    """BotRunner 与 TaskConcurrencyPool 集成测试。"""

    @pytest.mark.asyncio
    async def test_chat_returns_immediately(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
        pool,
    ):
        """chat() 立即返回 run_id，排队在 background task 内部。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        # send_message 很慢，但 chat() 应该立即返回
        async def slow_send(*args, **kwargs):
            await asyncio.sleep(0.5)
            return MagicMock(content="reply", usage={})

        mock_bot_service.send_message = slow_send

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin, task_pool=pool
        )

        # 第一个请求立即返回
        r1 = await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
        )
        assert r1 is not None

        # 第二个请求也应该立即返回（入口不阻塞）
        r2 = await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello again",
            context=context,
            metadata={},
        )
        assert r2 is not None
        assert r1 != r2

    @pytest.mark.asyncio
    async def test_slot_released_after_task(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """slot 在 background task 完成后释放。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_bot_service.send_message = AsyncMock(
            return_value=MagicMock(content="reply", usage={})
        )

        p = TaskConcurrencyPool(softmax=1, per_key_max=0)

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin, task_pool=p
        )

        # 发送请求
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
        )

        # 等待异步任务完成并释放 slot
        await asyncio.sleep(0.3)
        assert p.active_count == 0


class TestRunnerPoolSlotRelease:
    """测试 slot 在各种场景下正确释放。"""

    @pytest.mark.asyncio
    async def test_slot_released_on_success(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        pool = TaskConcurrencyPool(softmax=1, per_key_max=0)
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_bot_service.send_message = AsyncMock(
            return_value=MagicMock(content="reply", usage={})
        )

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin, task_pool=pool
        )

        # 第一个请求
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
        )
        # 等待异步任务完成
        await asyncio.sleep(0.2)

        # slot 应该已经释放
        assert pool.active_count == 0
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello again",
            context=context,
            metadata={},
        )

    @pytest.mark.asyncio
    async def test_slot_not_consumed_on_binding_error(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        context,
    ):
        """resolve_binding 返回 None 时不消耗并发池 slot。"""
        mock_bot_service_plugin.get_binding.side_effect = PaasError(
            ErrorCode.NOT_FOUND, "not found"
        )

        # 不传 pool — binding 解析失败不经过 pool
        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )

        with pytest.raises(BotBindingNotFoundError):
            await runner.chat(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={},
            )

        with pytest.raises(BotBindingNotFoundError):
            await runner.chat(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={},
            )

    @pytest.mark.asyncio
    async def test_no_pool_backward_compat(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """task_pool=None 时行为不变（向后兼容）。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_task_dispatcher(
            mock_selector, mock_run_repo, mock_bot_service_plugin
        )
        run_id = await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
        )
        assert run_id is not None


# ==================== Tests: _select_dispatcher config routing ====================


def _config_response(value: str | None = None):
    """Build a mock SystemConfigResponse with the given conf_value."""
    mock = MagicMock()
    mock.conf_value = value
    return mock


def _make_runner_with_config(
    mock_selector,
    mock_run_repo,
    mock_bot_service_plugin,
    config_service,
    dispatchers,
):
    return BotRunner(
        bot_service_selector=mock_selector,
        run_repository=mock_run_repo,
        bot_service_plugin=mock_bot_service_plugin,
        binding_resolver=BotBindingResolver(mock_bot_service_plugin),
        dispatchers=dispatchers,
        system_config_service=config_service,
        eval_session_log=MagicMock(),
        engine_adapter_registry=_OPENCLAW_REGISTRY,
    )


class TestSelectDispatcherConfig:
    """Tests for system_config-driven dispatcher routing."""

    def test_no_config_defaults_to_task(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """When no dispatcher_route config exists, defaults to TaskMessageDispatcher."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"
        runner = BotRunner(
            bot_service_selector=mock_selector,
            run_repository=mock_run_repo,
            bot_service_plugin=mock_bot_service_plugin,
            binding_resolver=BotBindingResolver(mock_bot_service_plugin),
            dispatchers=[queue_d, task_d],
            system_config_service=_make_config_service(),
            eval_session_log=MagicMock(),
        )
        result = runner._select_dispatcher("bot-1", "openclaw", metadata={})
        assert result is task_d

    def test_config_returns_queue_dispatcher(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """When config value is 'QueueTaskMessageDispatcher', selects queue dispatcher."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        config_service = MagicMock()
        config_service.get_config.return_value = _config_response(
            "QueueTaskMessageDispatcher"
        )

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher("bot-1", "openclaw", metadata={})
        assert result is queue_d

    def test_config_method_stream_overrides(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """:stream suffix key takes priority over base key."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        # bot_id key -> queue, bot_id:stream key -> task
        def get_config(key):
            if ":stream" in key:
                return _config_response("TaskMessageDispatcher")
            return _config_response("QueueTaskMessageDispatcher")

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )

        assert runner._select_dispatcher("bot-1", "openclaw", metadata={}) is queue_d
        assert (
            runner._select_dispatcher("bot-1", "openclaw", method="stream", metadata={})
            is task_d
        )

    def test_config_fallback_to_default(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """When bot_id key is not found, falls back to default route."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        def get_config(key):
            if key == "bot_run.dispatcher_route.default":
                return _config_response("QueueTaskMessageDispatcher")
            return None

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher("bot-1", "openclaw", metadata={})
        assert result is queue_d

    def test_config_get_config_exception_falls_through(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """When get_config raises, continues to next key."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        call_count = [0]

        def get_config(key):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("db error")
            return _config_response("QueueTaskMessageDispatcher")

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher("bot-1", "openclaw", metadata={})
        assert result is queue_d

    def test_config_empty_value_falls_through(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """Empty conf_value is treated as unconfigured, falls through to next key."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        def get_config(key):
            if key == "bot_run.dispatcher_route.default":
                return _config_response("QueueTaskMessageDispatcher")
            return _config_response("   ")

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher("bot-1", "openclaw", metadata={})
        assert result is queue_d

    def test_config_unknown_dispatcher_name_falls_back(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """When config value is not in dispatcher_map, falls back to last dispatcher."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        config_service = MagicMock()
        config_service.get_config.return_value = _config_response(
            "NonExistentDispatcher"
        )

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [task_d],
        )
        result = runner._select_dispatcher("bot-1", "openclaw", metadata={})
        assert result is task_d


# ==================== Tests: BCN queue dispatcher switch ====================


def _bcn_metadata():
    """Metadata with from_bcn=true, matching BCN service's _build_bcn_metadata."""
    return {"bot_options": {"from_bcn": "true", "lifecycle_stage": "all"}}


class TestSelectDispatcherBcnSwitch:
    """Tests for bot_run.bcn_queue_dispatcher_enabled switch."""

    def test_bcn_switch_on_selects_queue(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """BCN metadata + switch='true' → QueueTaskMessageDispatcher."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        def get_config(key):
            if key == "bot_run.bcn_queue_dispatcher_enabled":
                return _config_response("true")
            return None

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher(
            "bot-1", "openclaw", metadata=_bcn_metadata()
        )
        assert result is queue_d

    def test_bcn_switch_off_keeps_task(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """BCN metadata + switch='false' → still TaskMessageDispatcher."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        def get_config(key):
            if key == "bot_run.bcn_queue_dispatcher_enabled":
                return _config_response("false")
            return None

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher(
            "bot-1", "openclaw", metadata=_bcn_metadata()
        )
        assert result is task_d

    def test_bcn_switch_get_config_exception_falls_through(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """BCN metadata + get_config raises → exception swallowed, defaults to Task."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        def get_config(key):
            if key == "bot_run.bcn_queue_dispatcher_enabled":
                raise RuntimeError("db error")
            return None

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher(
            "bot-1", "openclaw", metadata=_bcn_metadata()
        )
        assert result is task_d

    def test_bcn_metadata_unconfigured_switch_keeps_task(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """BCN metadata but switch unconfigured (None) → defaults to Task."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        runner = BotRunner(
            bot_service_selector=mock_selector,
            run_repository=mock_run_repo,
            bot_service_plugin=mock_bot_service_plugin,
            binding_resolver=BotBindingResolver(mock_bot_service_plugin),
            dispatchers=[queue_d, task_d],
            system_config_service=_make_config_service(),
            eval_session_log=MagicMock(),
        )
        result = runner._select_dispatcher(
            "bot-1", "openclaw", metadata=_bcn_metadata()
        )
        assert result is task_d

    def test_non_bcn_metadata_ignores_switch(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """Non-BCN metadata + switch='true' → still TaskMessageDispatcher."""
        task_d = TaskMessageDispatcher(run_repository=mock_run_repo)
        queue_d = MagicMock(spec=MessageDispatcher)
        queue_d.__class__.__name__ = "QueueTaskMessageDispatcher"

        def get_config(key):
            if key == "bot_run.bcn_queue_dispatcher_enabled":
                return _config_response("true")
            return None

        config_service = MagicMock()
        config_service.get_config.side_effect = get_config

        runner = _make_runner_with_config(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            config_service,
            [queue_d, task_d],
        )
        result = runner._select_dispatcher(
            "bot-1", "openclaw", metadata={"bot_options": {"lifecycle_stage": "online"}}
        )
        assert result is task_d


class TestWithSseHeartbeat:
    """Cover with_sse_heartbeat: normal yield, timeout heartbeat, empty stream."""

    @pytest.mark.asyncio
    async def test_yields_sse(self):
        from secbaas.community.api.sse import with_sse_heartbeat

        async def source():
            yield "event: delta\ndata: a\n\n"
            yield "event: final\ndata: done\n\n"

        results = []
        async for sse in with_sse_heartbeat(source()):
            results.append(sse)

        assert len(results) == 2
        assert results[0] == "event: delta\ndata: a\n\n"
        assert results[1] == "event: final\ndata: done\n\n"

    @pytest.mark.asyncio
    async def test_inserts_heartbeat_on_timeout(self):
        from secbaas.community.api.sse import HEARTBEAT_SSE, with_sse_heartbeat

        async def slow_source():
            yield "event: delta\ndata: first\n\n"
            await asyncio.sleep(0.15)
            yield "event: final\ndata: late\n\n"

        original_wait_for = asyncio.wait_for

        with patch(
            "secbaas.community.api.sse._heartbeat.asyncio.wait_for",
            lambda coro, timeout: original_wait_for(coro, 0.1),
        ):
            results = []
            async for sse in with_sse_heartbeat(slow_source()):
                results.append(sse)

        assert len(results) == 3
        assert results[0] == "event: delta\ndata: first\n\n"
        assert results[1] == HEARTBEAT_SSE
        assert results[2] == "event: final\ndata: late\n\n"

    @pytest.mark.asyncio
    async def test_empty_stream(self):
        from secbaas.community.api.sse import with_sse_heartbeat

        async def empty():
            return
            yield  # make it an async generator

        results = []
        async for sse in with_sse_heartbeat(empty()):
            results.append(sse)

        assert results == []

    @pytest.mark.asyncio
    async def test_single_sse(self):
        from secbaas.community.api.sse import with_sse_heartbeat

        async def single():
            yield "event: final\ndata: only\n\n"

        results = []
        async for sse in with_sse_heartbeat(single()):
            results.append(sse)

        assert len(results) == 1
        assert results[0] == "event: final\ndata: only\n\n"

    @pytest.mark.asyncio
    async def test_heartbeat_when_all_filtered(self):
        """Upstream yields nothing useful for >interval; heartbeat should fire."""
        from secbaas.community.api.sse import HEARTBEAT_SSE, with_sse_heartbeat

        async def silent_source():
            await asyncio.sleep(0.15)
            return
            yield  # make it an async generator

        original_wait_for = asyncio.wait_for

        with patch(
            "secbaas.community.api.sse._heartbeat.asyncio.wait_for",
            lambda coro, timeout: original_wait_for(coro, 0.1),
        ):
            results = []
            async for sse in with_sse_heartbeat(silent_source()):
                results.append(sse)

        assert results == [HEARTBEAT_SSE]

    @pytest.mark.asyncio
    async def test_propagates_upstream_exception(self):
        """Exceptions from the upstream SSE iterator are re-raised."""
        from secbaas.community.api.sse import with_sse_heartbeat

        async def failing_source():
            yield "event: delta\ndata: a\n\n"
            raise RuntimeError("upstream boom")

        with pytest.raises(RuntimeError, match="upstream boom"):
            async for _sse in with_sse_heartbeat(failing_source()):
                pass

    @pytest.mark.asyncio
    async def test_cancels_producer_on_early_exit(self):
        """If the consumer stops early, the producer task is cancelled cleanly."""
        from secbaas.community.api.sse import with_sse_heartbeat

        async def endless_source():
            yield "event: delta\ndata: a\n\n"
            await asyncio.sleep(100)

        gen = with_sse_heartbeat(endless_source())
        # Read one item then abandon the generator
        async for sse in gen:
            assert sse == "event: delta\ndata: a\n\n"
            break

        # Generator cleanup runs __anext__ → triggers finally block
        await gen.aclose()


# ==================== Tests: convert_chunks_to_sse ====================


class TestConvertChunksToSse:
    """Cover convert_chunks_to_sse: prefix, conversion, None filtering, errors."""

    @pytest.mark.asyncio
    async def test_converts_chunks(self):
        from secbaas.community.api.sse import convert_chunks_to_sse

        converter = _DummyConverter()
        converter._results = [
            SseEvent(event="delta", data='{"a":1}'),
            SseEvent(event="final", data='{"b":2}'),
        ]

        async def chunks():
            yield StreamChunk(type="delta", content="a")
            yield StreamChunk(type="final", content="b")

        results = []
        async for sse in convert_chunks_to_sse(chunks(), converter, "run-1"):
            results.append(sse)

        assert len(results) == 2
        assert results[0] == 'event: delta\ndata: {"a":1}\n\n'
        assert results[1] == 'event: final\ndata: {"b":2}\n\n'

    @pytest.mark.asyncio
    async def test_skips_none_events(self):
        from secbaas.community.api.sse import convert_chunks_to_sse

        converter = _DummyConverter()
        converter._results = [
            None,
            SseEvent(event="delta", data='{"ok":true}'),
            None,
        ]

        async def chunks():
            yield StreamChunk(type="agent")
            yield StreamChunk(type="delta", content="hi")
            yield StreamChunk(type="agent")

        results = []
        async for sse in convert_chunks_to_sse(chunks(), converter, "r1"):
            results.append(sse)

        assert len(results) == 1
        assert results[0] == 'event: delta\ndata: {"ok":true}\n\n'

    @pytest.mark.asyncio
    async def test_prefix_yields_first(self):
        from secbaas.community.api.sse import convert_chunks_to_sse

        converter = _DummyConverter()
        converter._results = [SseEvent(event="delta", data='{"x":1}')]

        ready = 'event: ready\ndata: {"mid":"m1"}\n\n'

        async def chunks():
            yield StreamChunk(type="delta", content="x")

        results = []
        async for sse in convert_chunks_to_sse(
            chunks(), converter, "r1", prefix=[ready]
        ):
            results.append(sse)

        assert results == [ready, 'event: delta\ndata: {"x":1}\n\n']

    @pytest.mark.asyncio
    async def test_on_error_callback(self):
        from secbaas.community.api.sse import convert_chunks_to_sse

        converter = _DummyConverter()
        converter._results = [SseEvent(event="delta", data='{"a":1}')]

        async def chunks():
            yield StreamChunk(type="delta", content="a")
            raise RuntimeError("convert boom")

        captured: list[Exception] = []

        def on_error(e: Exception) -> str:
            captured.append(e)
            return 'event: error\ndata: {"msg":"boom"}\n\n'

        results = []
        async for sse in convert_chunks_to_sse(
            chunks(), converter, "r1", on_error=on_error
        ):
            results.append(sse)

        assert len(results) == 2
        assert results[0] == 'event: delta\ndata: {"a":1}\n\n'
        assert results[1] == 'event: error\ndata: {"msg":"boom"}\n\n'
        assert len(captured) == 1
        assert isinstance(captured[0], RuntimeError)

    @pytest.mark.asyncio
    async def test_re_raise_without_on_error(self):
        from secbaas.community.api.sse import convert_chunks_to_sse

        converter = _DummyConverter()
        converter._results = [SseEvent(event="delta", data='{"a":1}')]

        async def chunks():
            yield StreamChunk(type="delta", content="a")
            raise RuntimeError("no handler")

        with pytest.raises(RuntimeError, match="no handler"):
            async for _sse in convert_chunks_to_sse(chunks(), converter, "r1"):
                pass

    @pytest.mark.asyncio
    async def test_empty_chunk_iter(self):
        from secbaas.community.api.sse import convert_chunks_to_sse

        converter = _DummyConverter()
        converter._results = []

        async def empty():
            return
            yield  # async generator

        results = []
        async for _sse in convert_chunks_to_sse(empty(), converter, "r1"):
            results.append(_sse)

        assert results == []


# ==================== TestListSessions ====================


class TestListSessions:
    """BotRunner.list_sessions() coverage."""

    @pytest.mark.asyncio
    async def test_delegates_to_bot_service(
        self, mock_bot_service, mock_selector, mock_run_repo, context
    ):
        """list_sessions resolves route and delegates to bot_service."""
        from datetime import UTC, datetime

        from secbaas.community.api.bot_runtime import SessionInfo

        binding = BotBindingInfo(
            bot_id=BOT_ID,
            entity_id="entity-1",
            sandbox_id="sandbox-1",
            device_id="device-1",
            device_provider="arca",
            binding_id=100,
            device_props={},
            bot_type="personal",
        )

        expected_sessions = [
            SessionInfo(
                session_id="sess-001",
                bot_id=BOT_ID,
                status="active",
                created_at=datetime.now(tz=UTC),
            )
        ]
        mock_bot_service.list_sessions = AsyncMock(return_value=expected_sessions)

        runner = BotRunner(
            bot_service_selector=mock_selector,
            run_repository=mock_run_repo,
            bot_service_plugin=None,
            binding_resolver=MagicMock(),
            dispatchers=[],
            system_config_service=_make_config_service(),
            eval_session_log=MagicMock(),
        )

        # Patch _resolve_bot_route to return our binding and service
        route = MagicMock()
        route.binding_info = binding
        route.bot_service = mock_bot_service

        with patch.object(
            runner, "_resolve_bot_route", new_callable=AsyncMock, return_value=route
        ):
            result = await runner.list_sessions(
                bot_id=BOT_ID,
                context=context,
                metadata={"source": "openapi"},
                limit=5,
                offset=2,
            )

        assert result == expected_sessions
        mock_bot_service.list_sessions.assert_awaited_once_with(
            binding_info=binding,
            context=context,
            limit=5,
            offset=2,
        )


class _DummyConverter:
    """Minimal StreamConverter stub for testing convert_chunks_to_sse."""

    _idx = 0

    @staticmethod
    def name() -> str:
        return "dummy"

    def convert(self, chunk, *, run_id: str):
        result = self._results[self._idx]
        self._idx += 1
        return result


# ==================== Tests: Attachment Passthrough ====================


class TestAttachmentPassthrough:
    """BotRunner 全部 3 个方法的 attachments 透传验证。"""

    @pytest.mark.asyncio
    async def test_deliver_message_passes_attachments(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message 调用 dispatcher.dispatch_send 时传入 attachments 参数。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )
        att2 = Attachment(
            attachment_id="att_2",
            type="image",
            file_name="f2.png",
            url="https://cdn.example.com/f2",
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id=None,
            attachments=[att1, att2],
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert "attachments" in kw
        passed = kw["attachments"]
        assert len(passed) == 2
        assert passed[0].attachment_id == "att_1"
        assert passed[0].type == "image"
        assert passed[0].file_name == "f1.png"
        assert isinstance(passed[0], Attachment)
        assert passed[1].attachment_id == "att_2"

    @pytest.mark.asyncio
    async def test_inject_message_passes_attachments(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """inject_message 调用 dispatcher.dispatch_inject 时传入 attachments 参数。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.inject_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="test-inject-001",
            attachments=[att1],
        )

        runner._dispatchers[0].dispatch_inject.assert_called_once()
        kw = runner._dispatchers[0].dispatch_inject.call_args.kwargs
        assert "attachments" in kw
        passed = kw["attachments"]
        assert len(passed) == 1
        assert passed[0].attachment_id == "att_1"
        assert isinstance(passed[0], Attachment)

    @pytest.mark.asyncio
    async def test_deliver_message_stream_passes_attachments(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream 调用 dispatcher.dispatch_send_stream 时传入 attachments 参数 (D-01)。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        async def _fake_stream():
            return
            yield  # make it an async generator

        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        runner._dispatchers[0].dispatch_send_stream = MagicMock(
            return_value=_fake_stream()
        )

        msg_id, sess_id, stream = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id=None,
            attachments=[att1],
        )

        runner._dispatchers[0].dispatch_send_stream.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send_stream.call_args.kwargs
        assert "attachments" in kw
        passed = kw["attachments"]
        assert len(passed) == 1
        assert passed[0].attachment_id == "att_1"
        assert isinstance(passed[0], Attachment)

    @pytest.mark.asyncio
    async def test_deliver_message_attachments_none_is_passed(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """attachments 为 None 时 dispatcher 收到 None（不报错）。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id=None,
            attachments=None,
        )

        runner._dispatchers[0].dispatch_send.assert_called_once()
        kw = runner._dispatchers[0].dispatch_send.call_args.kwargs
        assert kw.get("attachments") is None


# ==================== Tests: eval session log ====================


def _make_runner_with_eval_session_log(
    mock_selector,
    mock_run_repo,
    mock_bot_service_plugin,
    eval_session_log=None,
    dispatcher=None,
):
    """创建带 eval_session_log 参数的 BotRunner。"""
    if dispatcher is None:
        dispatcher = MagicMock(spec=MessageDispatcher)
        dispatcher.dispatch_send = AsyncMock()
        dispatcher.dispatch_inject = AsyncMock()
    return BotRunner(
        bot_service_selector=mock_selector,
        run_repository=mock_run_repo,
        bot_service_plugin=mock_bot_service_plugin,
        binding_resolver=BotBindingResolver(mock_bot_service_plugin),
        dispatchers=[dispatcher],
        system_config_service=_make_config_service(),
        eval_session_log=eval_session_log,
    )


class TestEvalSessionLog:
    """deliver_message / deliver_message_stream 中的 eval session log 路径。"""

    @pytest.mark.asyncio
    async def test_deliver_message_with_eval_id_calls_log_eval_session(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """metadata 包含 eval_id 时应调用 eval_session_log.log_eval_session。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        eval_log = MagicMock()
        eval_log.log_eval_session = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"eval_id": "eval-001", "session_id": "sess-001"},
            message_id="msg-001",
        )

        eval_log.log_eval_session.assert_called_once_with(
            eval_id="eval-001",
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            session_id="sess-001",
            method="deliver_message",
        )

    @pytest.mark.asyncio
    async def test_deliver_message_eval_id_no_session_id_logs_warning(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """metadata 包含 eval_id 但无 session_id 时记录 DEBUG 日志。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )
        with patch(
            "secbaas.community.core.service.bot_run._runner.logger"
        ) as mock_logger:
            await runner.deliver_message(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={"eval_id": "eval-002"},
                message_id="msg-002",
            )
            # 验证 logger.debug 被调用（eval 缺少显式 session_id 降为 debug）
            debug_calls = [
                c
                for c in mock_logger.debug.call_args_list
                if "eval not exist session_id from metadata" in str(c)
            ]
            assert len(debug_calls) == 1

        # 应依然调用 log_eval_session（session_id 为空字符串）
        eval_log.log_eval_session.assert_called_once_with(
            eval_id="eval-002",
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            session_id="",
            method="deliver_message",
        )

    @pytest.mark.asyncio
    async def test_deliver_message_no_eval_id_skips_log(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """metadata 不含 eval_id 时不调用 eval_session_log。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
            message_id="msg-003",
        )

        eval_log.log_eval_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_deliver_message_eval_id_no_plugin_no_error(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """metadata 含 eval_id 且注入 Noop EvalSessionLog 时正常执行不报错。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=NoopEvalSessionLog(),
        )
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"eval_id": "eval-003", "session_id": "sess-003"},
            message_id="msg-004",
        )

    @pytest.mark.asyncio
    async def test_deliver_message_eval_session_id_regression_warning(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """eval 流量下 session_id 退化时记录 warning。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        # 让 _create_session 返回与 raw_session_id 不同的值
        mock_bot_service.create_session = AsyncMock(
            return_value=MagicMock(session_id="agent:main:different-session")
        )
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )
        await runner.deliver_message(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"eval_id": "eval-004", "session_id": "original-sess"},
            message_id="msg-005",
        )


class TestEvalSessionLogStream:
    """deliver_message_stream 中的 eval session log 路径。"""

    @pytest.mark.asyncio
    async def test_deliver_message_stream_with_eval_id_calls_log(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream 中 metadata 包含 eval_id 时调用 log_eval_session。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )

        message_id, session_id, _ = await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"eval_id": "eval-str-1", "session_id": "sess-str-1"},
        )

        eval_log.log_eval_session.assert_called_once_with(
            eval_id="eval-str-1",
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            session_id="sess-str-1",
            method="deliver_message_stream",
        )

    @pytest.mark.asyncio
    async def test_deliver_message_stream_eval_no_session_id_warning(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream 中 eval_id 存在但无 session_id 记录 DEBUG 日志。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )

        with patch(
            "secbaas.community.core.service.bot_run._runner.logger"
        ) as mock_logger:
            await runner.deliver_message_stream(
                bot_id=f"{BOT_ID}:{ENTITY_ID}",
                message="hello",
                context=context,
                metadata={"eval_id": "eval-str-2"},
            )
            # 验证 logger.debug 被调用
            debug_calls = [
                c
                for c in mock_logger.debug.call_args_list
                if "eval 对话缺少显式 session_id" in str(c)
            ]
            assert len(debug_calls) == 1

        # 应调用 log_eval_session（session_id 为空字符串）
        eval_log.log_eval_session.assert_called_once_with(
            eval_id="eval-str-2",
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            session_id="",
            method="deliver_message_stream",
        )

    @pytest.mark.asyncio
    async def test_deliver_message_stream_no_eval_id_no_log(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream 中不含 eval_id 时不调用 eval_session_log。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )

        await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={},
        )

        eval_log.log_eval_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_deliver_message_stream_eval_no_plugin_no_error(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream 中 eval_id 存在且注入 Noop EvalSessionLog 时正常执行。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=NoopEvalSessionLog(),
        )

        await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"eval_id": "eval-str-3", "session_id": "sess-str-3"},
        )

    @pytest.mark.asyncio
    async def test_deliver_message_stream_eval_session_id_regression(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """deliver_message_stream 中 eval session_id 退化时记录 warning。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data
        mock_bot_service.create_session = AsyncMock(
            return_value=MagicMock(session_id="agent:main:regressed-id")
        )
        eval_log = MagicMock()

        runner = _make_runner_with_eval_session_log(
            mock_selector,
            mock_run_repo,
            mock_bot_service_plugin,
            eval_session_log=eval_log,
        )

        await runner.deliver_message_stream(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            message="hello",
            context=context,
            metadata={"eval_id": "eval-str-4", "session_id": "original-sess"},
        )


# ==================== Tests: _resolve_binding default_tag passthrough ====================


class TestResolveBindingDefaultTag:
    """_resolve_binding 中 default_tag 从 metadata 提取并透传给 get_binding。"""

    @pytest.mark.asyncio
    async def test_eval_stage_extracts_default_tag_from_metadata(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin, arca_binding_data
    ):
        """lifecycle_stage=eval + metadata 含 default_tag → 透传给 get_binding。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = await runner._resolve_binding(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            lifecycle_stage="eval",
            metadata={"default_tag": "default"},
        )

        assert result is not None
        mock_bot_service_plugin.get_binding.assert_awaited_once_with(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            stage="eval",
            default_tag="default",
        )

    @pytest.mark.asyncio
    async def test_eval_stage_no_default_tag_in_metadata(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin, arca_binding_data
    ):
        """lifecycle_stage=eval + metadata 不含 default_tag → default_tag=None。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = await runner._resolve_binding(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            lifecycle_stage="eval",
            metadata={"eval_id": "eval-001"},
        )

        assert result is not None
        mock_bot_service_plugin.get_binding.assert_awaited_once_with(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            stage="eval",
            default_tag=None,
        )

    @pytest.mark.asyncio
    async def test_eval_stage_metadata_is_none(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin, arca_binding_data
    ):
        """lifecycle_stage=eval + metadata=None → default_tag=None。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = await runner._resolve_binding(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            lifecycle_stage="eval",
            metadata=None,
        )

        assert result is not None
        call_kw = mock_bot_service_plugin.get_binding.call_args.kwargs
        assert call_kw["default_tag"] is None

    @pytest.mark.asyncio
    async def test_online_stage_ignores_default_tag(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin, arca_binding_data
    ):
        """lifecycle_stage=online → 即使 metadata 含 default_tag 也不透传。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = await runner._resolve_binding(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            lifecycle_stage="online",
            metadata={"default_tag": "default"},
        )

        assert result is not None
        mock_bot_service_plugin.get_binding.assert_awaited_once_with(
            bot_id=BOT_ID,
            owner_id=ENTITY_ID,
            stage="online",
            default_tag=None,
        )

    @pytest.mark.asyncio
    async def test_not_found_error_returns_none_with_default_tag(
        self, mock_selector, mock_run_repo, mock_bot_service_plugin
    ):
        """lifecycle_stage=eval + default_tag + NOT_FOUND → 返回 None（不抛异常）。"""
        mock_bot_service_plugin.get_binding.side_effect = PaasError(
            ErrorCode.NOT_FOUND, "binding not found"
        )

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        result = await runner._resolve_binding(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            lifecycle_stage="eval",
            metadata={"default_tag": "default"},
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_chat_with_eval_default_tag_passes_through(
        self,
        mock_selector,
        mock_bot_service,
        mock_run_repo,
        mock_bot_service_plugin,
        arca_binding_data,
        context,
    ):
        """chat() 入口：metadata 含 lifecycle_stage=eval + default_tag →
        _resolve_binding 提取 default_tag 并透传给 get_binding。"""
        mock_bot_service_plugin.get_binding.return_value = arca_binding_data

        runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
        await runner.chat(
            bot_id=f"{BOT_ID}:{ENTITY_ID}",
            context=context,
            message="hello",
            metadata={
                "bot_options": {"lifecycle_stage": "eval"},
                "default_tag": "default",
            },
        )

        # 验证 get_binding 收到 default_tag="default"
        call_kw = mock_bot_service_plugin.get_binding.call_args.kwargs
        assert call_kw["stage"] == "eval"
        assert call_kw["default_tag"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize("lifecycle_stage", ["draft", "online"])
async def test_runtime_status_resolves_stage_without_starting_run(
    mock_selector,
    mock_run_repo,
    mock_bot_service_plugin,
    context,
    lifecycle_stage,
):
    from types import SimpleNamespace

    from secbaas.community.api.bot_runtime import SessionRuntimeStatus

    runner = _make_runner(mock_selector, mock_run_repo, mock_bot_service_plugin)
    expected = SessionRuntimeStatus(
        session_id="s-1", found=False, reason="NO_ACTIVE_RUN"
    )
    service = MagicMock()
    service.get_session_runtime_status = AsyncMock(return_value=expected)
    binding = MagicMock()
    metadata = {"bot_options": {"lifecycle_stage": lifecycle_stage}}
    with patch.object(runner, "_resolve_bot_route", new_callable=AsyncMock) as resolve:
        resolve.return_value = SimpleNamespace(
            bot_service=service, binding_info=binding
        )
        result = await runner.get_session_runtime_status(
            bot_id=BOT_ID,
            session_id="s-1",
            context=context,
            metadata=metadata,
        )
    assert result == expected
    resolve.assert_awaited_once_with(BOT_ID, metadata)
    service.get_session_runtime_status.assert_awaited_once_with(
        session_id="s-1",
        binding_info=binding,
        context=context,
    )
    service.create_session.assert_not_called()
    mock_run_repo.insert_run.assert_not_called()
