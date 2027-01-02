"""test async chat client pool; focused regression tests and fixtures."""

import asyncio
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from secbaas.community.bootstrap._chat_transport import build_chat_transport
from secbaas.community.core.service.bot_run._chat_errors import (
    _LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE,
    WebSocketCleanCloseError,
)

from ._async_chat_pool_support import (
    _FakeChatClient,
)
from ._async_chat_pool_support import (
    mock_chat_client as mock_chat_client,
)
from ._async_chat_pool_support import (
    mock_chat_client_class as mock_chat_client_class,
)


class TestConstructor:
    def test_defaults(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport,
        )
        assert pool._max_size == 100
        assert pool._max_conns_per_sandbox == 1
        assert pool._max_concurrent_per_conn == 0
        assert pool._session_key_timeout == 30.0
        assert pool._max_retries == 1
        assert pool._retry_base_backoff == 0.5
        assert pool._handshake_retry_budget_seconds == 180.0

    def test_custom_params(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport,
            max_size=50,
            max_conns_per_sandbox=5,
            max_concurrent_per_conn=3,
            session_key_timeout=10.0,
            max_retries=2,
            retry_base_backoff=1.0,
            handshake_retry_budget_seconds=12.5,
        )
        assert pool._max_size == 50
        assert pool._max_conns_per_sandbox == 5
        assert pool._max_concurrent_per_conn == 3
        assert pool._session_key_timeout == 10.0
        assert pool._max_retries == 2
        assert pool._retry_base_backoff == 1.0
        assert pool._handshake_retry_budget_seconds == 12.5


class TestParamPassthrough:
    @pytest.mark.asyncio
    async def test_params_passed_to_client(self, mock_chat_client_class):
        """New pool params are passed to created AsyncChatClient instances."""
        mock_cls, mock_client = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        transport = MagicMock()
        factory = MagicMock(return_value=transport)
        pool = AsyncChatClientPool(
            transport_factory=factory,
            max_concurrent_per_conn=5,
            session_key_timeout=15.0,
            max_retries=3,
            retry_base_backoff=2.0,
        )
        await pool.get("sandbox-1", "ws://host/ws")

        mock_cls.assert_called_once_with(
            transport=transport,
            max_retries=3,
            retry_base_backoff=2.0,
            ignore_case=False,
            interaction_service=None,
            sensitive_bypass_keys_loader=ANY,
        )

        factory.assert_called_once_with(
            uri="ws://host/ws",
            mode="off",
            headers=None,
            ignore_case=False,
            proxypass_token_minter=None,
        )

        # 未注入 system_config_service 时，loader 返回空豁免列表
        loader = mock_cls.call_args.kwargs["sensitive_bypass_keys_loader"]
        assert loader() == ()

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_enabled_interaction_service_passed_to_new_client(
        self, mock_chat_client_class
    ):
        mock_cls, _ = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        config_service = MagicMock()
        # 构造调用按序读三键：A2A_CLIENT_MODE → SESSION_KEY_IGNORE_CASE →
        # INTERACTION_PROCESS（B2 工厂配置门），side_effect 按位序供给。
        config_service.get_config.side_effect = [
            MagicMock(conf_value="off"),
            MagicMock(conf_value="false"),
            MagicMock(conf_value="true"),
        ]
        interaction_service = MagicMock()
        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport,
            system_config_service=config_service,
            interaction_service=interaction_service,
        )

        await pool.get("sandbox-1", "ws://host/ws")

        assert mock_cls.call_args.kwargs["interaction_service"] is interaction_service
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_disabled_interaction_service_not_passed_to_new_client(
        self, mock_chat_client_class
    ):
        mock_cls, _ = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        config_service = MagicMock()
        config_service.get_config.side_effect = [
            MagicMock(conf_value="false"),
            MagicMock(conf_value="false"),
        ]
        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport,
            system_config_service=config_service,
            interaction_service=MagicMock(),
        )

        await pool.get("sandbox-1", "ws://host/ws")

        assert mock_cls.call_args.kwargs["interaction_service"] is None
        await pool.close_all()


class TestReconnectAwareness:
    @pytest.mark.asyncio
    async def test_pick_idle_skips_reconnecting(self, mock_chat_client_class):
        """_pick_idle should skip connections that are reconnecting."""
        mock_cls, mock_client = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )
        await pool.get("sandbox-1", "ws://host/ws")

        # 模拟连接正在重连
        mock_client.is_reconnecting = True

        # _pick_idle 应该返回 None（跳过重连中的连接）
        result = pool._pick_idle("sandbox-1")
        assert result is None

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_pick_least_sessions_skips_reconnecting(self, mock_chat_client_class):
        """_pick_least_sessions should skip reconnecting connections."""
        mock_cls, mock_client = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
            _ConnEntry,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport,
        )

        # 创建一个重连中的 entry
        reconnecting_client = MagicMock()
        reconnecting_client.is_connected = True
        reconnecting_client.is_reconnecting = True
        reconnecting_client.active_session_count = 0

        # 创建一个正常的 entry
        normal_client = MagicMock()
        normal_client.is_connected = True
        normal_client.is_reconnecting = False
        normal_client.active_session_count = 2

        entries = [
            _ConnEntry(client=reconnecting_client),
            _ConnEntry(client=normal_client),
        ]

        result = pool._pick_least_sessions(entries)
        # 应该跳过重连中的，选择正常的
        assert result is normal_client

    @pytest.mark.asyncio
    async def test_remove_unhealthy_removes_reconnecting(self, mock_chat_client_class):
        """_remove_unhealthy removes reconnecting connections."""
        mock_cls, mock_client = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )
        await pool.get("sandbox-1", "ws://host/ws")

        # 模拟连接正在重连
        mock_client.is_reconnecting = True

        pool._remove_unhealthy("sandbox-1")

        # 重连中的连接应该被移除
        assert "sandbox-1" not in pool._clients

        await pool.close_all()


class TestSessionRoutedGet:
    """取消/关联操作绝不能走负载均衡分配——A2A 的 CancelTask 依赖建连
    实例内的 engine_task_id 记录，发到别的连接就是 RUN_NOT_TRACKED。"""

    @pytest.mark.asyncio
    async def test_session_owner_wins_even_when_busy(self, mock_chat_client_class):
        """默认 max_conns_per_sandbox=2 下"唯一在跑请求 + 取消"原本会扩
        出第二条无记录的连接——session_routed get 必须直落持有者，零新建。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
            _ConnEntry,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )
        owner = MagicMock()
        owner.tracks_session = MagicMock(return_value=True)
        pool._clients["sbx-1"] = [_ConnEntry(client=owner, a2a_mode="on")]

        result = await pool.get("sbx-1", "ws://host/ws", None, session_key="sk-run")

        assert result is owner, "取消必须命中持有者连接,不得新建/扩容"
        mock_chat_client_class[0].assert_not_called()
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_mode_stale_owner_is_still_routed(self, mock_chat_client_class):
        """模式翻转后仍在途的旧连接（mode-stale）继续服务它的 run——归
        属查找不校验连接模式快照。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
            _ConnEntry,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )
        owner = MagicMock()
        owner.tracks_session = MagicMock(return_value=True)
        pool._clients["sbx-2"] = [_ConnEntry(client=owner, a2a_mode="on")]

        result = await pool.get("sbx-2", "ws://host/ws", None, session_key="sk-run")
        assert result is owner
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_no_owner_falls_back_to_plain_allocation(
        self, mock_chat_client_class
    ):
        """无归属（未开跑/已收口）→ 正常分配路径行为不变。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )
        result = await pool.get(
            "sbx-3", "ws://host/ws", None, session_key="ghost-session"
        )
        assert result is mock_chat_client_class[1]
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_owner_probe_failure_isolated(self, mock_chat_client_class):
        """单条连接 tracks_session 抛错不传染——继续查其它连接。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
            _ConnEntry,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )
        broken = MagicMock()
        broken.tracks_session = MagicMock(side_effect=RuntimeError("boom"))
        owner = MagicMock()
        owner.tracks_session = MagicMock(return_value=True)
        pool._clients["sbx-4"] = [
            _ConnEntry(client=broken),
            _ConnEntry(client=owner),
        ]

        result = await pool.get("sbx-4", "ws://host/ws", None, session_key="sk-run")
        assert result is owner
        await pool.close_all()


class TestDiscard:
    def _pool(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        return AsyncChatClientPool(transport_factory=build_chat_transport)

    @pytest.mark.asyncio
    async def test_discard_removes_entry_and_closes(self):
        """discard 移出指定连接并异步关闭。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            _ConnEntry,
        )

        pool = self._pool()
        client = MagicMock()
        client.close = AsyncMock()
        pool._clients["sbx-1"] = [_ConnEntry(client=client)]

        pool.discard(client)

        assert "sbx-1" not in pool._clients
        await asyncio.sleep(0)
        client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_discard_keeps_other_entries(self):
        """同一 sandbox 下其它连接保留，只移除命中的一条。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            _ConnEntry,
        )

        pool = self._pool()
        dead = MagicMock()
        dead.close = AsyncMock()
        alive = MagicMock()
        alive.close = AsyncMock()
        pool._clients["sbx-2"] = [
            _ConnEntry(client=alive),
            _ConnEntry(client=dead),
        ]

        pool.discard(dead)

        assert [entry.client for entry in pool._clients["sbx-2"]] == [alive]
        await asyncio.sleep(0)
        dead.close.assert_awaited_once()
        alive.close.assert_not_awaited()
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_discard_is_idempotent(self):
        """重复 discard 不抛错，也不重复关闭。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            _ConnEntry,
        )

        pool = self._pool()
        client = MagicMock()
        client.close = AsyncMock()
        pool._clients["sbx-3"] = [_ConnEntry(client=client)]

        pool.discard(client)
        pool.discard(client)

        await asyncio.sleep(0)
        client.close.assert_awaited_once()


class TestTotalConnections:
    @pytest.mark.asyncio
    async def test_total_connections(self, mock_chat_client_class):
        mock_cls, mock_client = mock_chat_client_class

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport,
        )
        assert pool.total_connections == 0

        await pool.get("sandbox-1", "ws://host/ws")
        assert pool.total_connections == 1

        await pool.get("sandbox-2", "ws://host/ws")
        assert pool.total_connections == 2

        await pool.close_all()
        assert pool.total_connections == 0


class TestHighConcurrency:
    """Verify that high-concurrency get() calls do not create more
    connections than max_conns_per_sandbox allows."""

    @pytest.fixture
    def fake_client_class(self):
        """Patch AsyncChatClient with _FakeChatClient."""
        with patch(
            "secbaas.community.core.service.bot_run._async_chat_client_pool.AsyncChatClient",
            _FakeChatClient,
        ):
            _FakeChatClient.reset_create_count()
            yield
            _FakeChatClient.reset_create_count()

    @pytest.mark.asyncio
    async def test_20_concurrent_max1_creates_exactly_1(self, fake_client_class):
        """20 concurrent coroutines with max_conns_per_sandbox=1 should
        create exactly 1 connection."""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=1
        )

        async def get_client():
            return await pool.get("sbx-1", "ws://host/ws")

        results = await asyncio.gather(*[get_client() for _ in range(20)])

        conns = pool._clients.get("sbx-1", [])
        assert len(conns) == 1, f"Expected 1 connection, got {len(conns)}"
        assert _FakeChatClient.get_create_count() == 1, (
            f"Expected 1 create call, got {_FakeChatClient.get_create_count()}"
        )
        # All 20 coroutines should share the same client instance
        unique_clients = set(id(r) for r in results)
        assert len(unique_clients) == 1, (
            f"Expected all results to be same client, got {len(unique_clients)} unique"
        )

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_20_concurrent_max2_creates_at_most_2(self, fake_client_class):
        """20 concurrent coroutines with max_conns_per_sandbox=2 should
        create at most 2 connections."""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=2
        )

        async def get_client():
            return await pool.get("sbx-2", "ws://host/ws")

        results = await asyncio.gather(*[get_client() for _ in range(20)])

        conns = pool._clients.get("sbx-2", [])
        assert len(conns) <= 2, f"Expected <= 2 connections, got {len(conns)}"
        assert _FakeChatClient.get_create_count() <= 2, (
            f"Expected <= 2 create calls, got {_FakeChatClient.get_create_count()}"
        )

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_20_concurrent_max1_busy_creates_exactly_1(self, fake_client_class):
        """20 concurrent coroutines, each marking the connection busy
        immediately after get(), with max=1 should still create exactly 1."""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=1
        )

        async def get_and_mark_busy():
            client = await pool.get("sbx-busy", "ws://host/ws")
            client._active = 1
            return client

        results = await asyncio.gather(*[get_and_mark_busy() for _ in range(20)])

        conns = pool._clients.get("sbx-busy", [])
        assert len(conns) == 1, f"Expected 1 connection, got {len(conns)}"
        assert _FakeChatClient.get_create_count() == 1, (
            f"Expected 1 create call, got {_FakeChatClient.get_create_count()}"
        )

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_20_concurrent_max1_staggered(self, fake_client_class):
        """20 coroutines with staggered start times (random small delays)
        with max=1 should create exactly 1 connection."""
        import random

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=1
        )

        async def get_staggered():
            await asyncio.sleep(random.uniform(0, 0.02))
            return await pool.get("sbx-staggered", "ws://host/ws")

        results = await asyncio.gather(*[get_staggered() for _ in range(20)])

        conns = pool._clients.get("sbx-staggered", [])
        assert len(conns) == 1, f"Expected 1 connection, got {len(conns)}"
        assert _FakeChatClient.get_create_count() == 1, (
            f"Expected 1 create call, got {_FakeChatClient.get_create_count()}"
        )

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_20_concurrent_max3_creates_at_most_3(self, fake_client_class):
        """20 concurrent coroutines with max_conns_per_sandbox=3 should
        create at most 3 connections."""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=3
        )

        async def get_client():
            return await pool.get("sbx-3", "ws://host/ws")

        results = await asyncio.gather(*[get_client() for _ in range(20)])

        conns = pool._clients.get("sbx-3", [])
        assert len(conns) <= 3, f"Expected <= 3 connections, got {len(conns)}"
        assert _FakeChatClient.get_create_count() <= 3, (
            f"Expected <= 3 create calls, got {_FakeChatClient.get_create_count()}"
        )

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_mixed_sandboxes_isolated(self, fake_client_class):
        """Concurrent calls for different sandbox_ids should not interfere.
        10 coroutines for sbx-A (max=1) + 10 for sbx-B (max=1) should
        create 1 connection per sandbox = 2 total."""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        pool = AsyncChatClientPool(
            transport_factory=build_chat_transport, max_conns_per_sandbox=1
        )

        async def get_a():
            return await pool.get("sbx-A", "ws://host/ws")

        async def get_b():
            return await pool.get("sbx-B", "ws://host/ws")

        await asyncio.gather(
            *[get_a() for _ in range(10)],
            *[get_b() for _ in range(10)],
        )

        assert len(pool._clients.get("sbx-A", [])) == 1
        assert len(pool._clients.get("sbx-B", [])) == 1
        assert _FakeChatClient.get_create_count() == 2

        await pool.close_all()


class TestReadIgnoreCase:
    """Cover _read_ignore_case branches: resp None, conf_value true/false."""

    def test_none_service_returns_false(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        result = AsyncChatClientPool._read_ignore_case(None)
        assert result is False

    def test_get_config_returns_none(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        svc = MagicMock()
        svc.get_config.return_value = None
        result = AsyncChatClientPool._read_ignore_case(svc)
        assert result is False

    def test_conf_value_true(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        svc = MagicMock()
        svc.get_config.return_value = MagicMock(conf_value="true")
        result = AsyncChatClientPool._read_ignore_case(svc)
        assert result is True

    def test_conf_value_true_with_whitespace(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        svc = MagicMock()
        svc.get_config.return_value = MagicMock(conf_value="  True  ")
        result = AsyncChatClientPool._read_ignore_case(svc)
        assert result is True

    def test_conf_value_false(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        svc = MagicMock()
        svc.get_config.return_value = MagicMock(conf_value="false")
        result = AsyncChatClientPool._read_ignore_case(svc)
        assert result is False

    def test_conf_value_none_in_response(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        svc = MagicMock()
        svc.get_config.return_value = MagicMock(conf_value=None)
        result = AsyncChatClientPool._read_ignore_case(svc)
        assert result is False

    def test_get_config_raises_returns_false(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        svc = MagicMock()
        svc.get_config.side_effect = RuntimeError("db error")
        result = AsyncChatClientPool._read_ignore_case(svc)
        assert result is False


class TestEnableProcessInteraction:
    @pytest.mark.parametrize(
        ("conf_value", "expected"),
        [
            ("true", True),
            ("  True  ", True),
            ("false", False),
            ("invalid", False),
            (None, False),
        ],
    )
    def test_reads_boolean_value(self, conf_value, expected):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )
        from secbaas.community.core.service.config import SystemConfigKey

        service = MagicMock()
        service.get_config.return_value = MagicMock(conf_value=conf_value)

        assert AsyncChatClientPool._enable_process_interaction(service) is expected
        service.get_config.assert_called_once_with(SystemConfigKey.INTERACTION_PROCESS)

    def test_none_service_returns_false(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        assert AsyncChatClientPool._enable_process_interaction(None) is False

    def test_missing_config_returns_false(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        service = MagicMock()
        service.get_config.return_value = None

        assert AsyncChatClientPool._enable_process_interaction(service) is False

    def test_read_failure_returns_false(self):
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        service = MagicMock()
        service.get_config.side_effect = RuntimeError("db unavailable")

        assert AsyncChatClientPool._enable_process_interaction(service) is False


class _ScriptedHandshakeChatClient:
    """connect() 行为按类级脚本驱动的假客户端。

    每个建连尝试移除 _connect_outcomes 的队首：None=成功，异常=抛出；
    脚本耗尽后按设备重启窗口语义持续抛干净关闭错。
    """

    _connect_outcomes: list[BaseException | None] = []
    _create_count = 0

    def __init__(self, **kwargs):
        _ScriptedHandshakeChatClient._create_count += 1
        self._active = 0
        self._connected = False
        self.is_reconnecting = False

    @classmethod
    def reset(cls):
        cls._connect_outcomes = []
        cls._create_count = 0

    @property
    def is_connected(self):
        return self._connected

    @property
    def active_session_count(self):
        return self._active

    @property
    def has_active_sessions(self):
        return self._active > 0

    async def connect(self):
        outcomes = _ScriptedHandshakeChatClient._connect_outcomes
        if outcomes:
            outcome = outcomes.pop(0)
        else:
            outcome = WebSocketCleanCloseError(_LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE)
        if outcome is not None:
            raise outcome
        self._connected = True

    async def close(self):
        self._connected = False


class TestHandshakeRetry:
    """握手期连接被对端干净关闭：有界等待重试 + 其余失败快速失败。"""

    @pytest.fixture
    def scripted_client_class(self):
        with patch(
            "secbaas.community.core.service.bot_run._async_chat_client_pool.AsyncChatClient",
            _ScriptedHandshakeChatClient,
        ):
            _ScriptedHandshakeChatClient.reset()
            yield _ScriptedHandshakeChatClient
            _ScriptedHandshakeChatClient.reset()

    @staticmethod
    def _factory_headers(factory: MagicMock) -> list[dict[str, str]]:
        return [call.kwargs["headers"] for call in factory.call_args_list]

    @pytest.mark.asyncio
    async def test_retry_recovers_within_budget(self, scripted_client_class):
        """设备重启窗口内前两次握手被干净关闭，第三次成功且入池复用。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        scripted_client_class._connect_outcomes = [
            WebSocketCleanCloseError(_LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE),
            WebSocketCleanCloseError(_LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE),
            None,
        ]
        factory = MagicMock()
        pool = AsyncChatClientPool(
            transport_factory=factory,
            handshake_retry_budget_seconds=2.5,
        )

        client = await pool.get("sbx-retry", "ws://host/ws")

        assert client.is_connected is True
        assert scripted_client_class._create_count == 3
        assert len(pool._clients["sbx-retry"]) == 1
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_bounded_budget_exhaustion_raises_typed_error(
        self, scripted_client_class
    ):
        """持续干净关闭直到预算耗尽：恰重试到预算尽，typed 错误上抛。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        scripted_client_class._connect_outcomes = []  # 永远干净关闭
        factory = MagicMock()
        pool = AsyncChatClientPool(
            transport_factory=factory,
            handshake_retry_budget_seconds=0.3,
        )

        with pytest.raises(WebSocketCleanCloseError) as exc_info:
            await pool.get("sbx-exhaust", "ws://host/ws")

        assert str(exc_info.value) == _LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE
        # 预算 0.3s < 首个退避 1s：sleep=min(1, 0.3) 后第二次失败即耗尽，
        # 真实时钟下 remaining<=0 → 不再尝试。
        assert scripted_client_class._create_count == 2
        assert pool.total_connections == 0
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_budget_zero_keeps_oneshot_behavior(self, scripted_client_class):
        """预算 0 保留一次性建连旧行为：不重试，typed 错误直接上抛。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        scripted_client_class._connect_outcomes = []
        factory = MagicMock()
        pool = AsyncChatClientPool(
            transport_factory=factory,
            handshake_retry_budget_seconds=0.0,
        )

        with pytest.raises(WebSocketCleanCloseError):
            await pool.get("sbx-zero", "ws://host/ws")

        assert scripted_client_class._create_count == 1
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_other_connect_failures_never_retried(self, scripted_client_class):
        """非干净关闭失败（鉴权/网络/超时/握手拒绝族）立即上抛，绝不重试。

        InvalidStatus 覆盖 HTTP 升级期鉴权拒绝（401/403/407），裸
        RuntimeError("Handshake failed: ...") 覆盖服务端 ok=False 的握手
        拒绝——两者都不是 WebSocketCleanCloseError，必须首次即上抛，
        防未来把 except 面放宽成 RuntimeError 时静默回归。
        """
        import websockets

        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        errors = (
            ValueError("bad target"),
            TimeoutError("Handshake timeout"),
            # HTTP 升级期鉴权拒绝（401/403/407）：InvalidStatus 不是
            # WebSocketCleanCloseError 也不是裸 RuntimeError
            websockets.exceptions.InvalidStatus(None),
            RuntimeError("Handshake failed: AUTH_REJECTED - token invalid"),
        )
        for error in errors:
            scripted_client_class._connect_outcomes = [error]
            factory = MagicMock()
            pool = AsyncChatClientPool(
                transport_factory=factory,
                handshake_retry_budget_seconds=10.0,
            )

            with pytest.raises(type(error)):
                await pool.get("sbx-fastfail", "ws://host/ws")

            assert scripted_client_class._create_count == 1
            await pool.close_all()
            scripted_client_class.reset()

    @pytest.mark.asyncio
    async def test_retry_remints_proxypass_token(self, scripted_client_class):
        """重试前重铸 token：attempt2 用新 token，且不改调用方原 headers。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        scripted_client_class._connect_outcomes = [
            WebSocketCleanCloseError(_LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE),
            None,
        ]
        factory = MagicMock()
        pool = AsyncChatClientPool(
            transport_factory=factory,
            handshake_retry_budget_seconds=0.3,
        )
        mint_calls = 0

        async def minter():
            nonlocal mint_calls
            mint_calls += 1
            return "fresh-token"

        headers = {"x-proxypass-token": "stale-token"}

        client = await pool.get(
            "sbx-remint", "ws://host/ws", headers, token_minter=minter
        )

        assert client.is_connected is True
        assert mint_calls == 1
        attempt_headers = self._factory_headers(factory)
        assert attempt_headers[0]["x-proxypass-token"] == "stale-token"
        assert attempt_headers[1]["x-proxypass-token"] == "fresh-token"
        # 调用方传入的 headers dict 不被池修改
        assert headers["x-proxypass-token"] == "stale-token"
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_remint_failure_keeps_last_known_token(self, scripted_client_class):
        """mint 失败沿用最近一次有效 header，不清空、不上抛 mint 异常。"""
        from secbaas.community.core.service.bot_run._async_chat_client_pool import (
            AsyncChatClientPool,
        )

        scripted_client_class._connect_outcomes = [
            WebSocketCleanCloseError(_LEGACY_CLOSED_UNEXPECTEDLY_MESSAGE),
            None,
        ]
        factory = MagicMock()
        pool = AsyncChatClientPool(
            transport_factory=factory,
            handshake_retry_budget_seconds=0.3,
        )

        async def broken_minter():
            raise RuntimeError("credential service down")

        headers = {"x-proxypass-token": "stale-token"}
        client = await pool.get(
            "sbx-mintfail", "ws://host/ws", headers, token_minter=broken_minter
        )

        assert client.is_connected is True
        attempt_headers = self._factory_headers(factory)
        assert attempt_headers[1]["x-proxypass-token"] == "stale-token"
        await pool.close_all()
