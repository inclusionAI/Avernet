"""test async chat concurrency; focused regression tests and fixtures."""

import asyncio

import pytest

from secbaas.community.core.service.bot_run._async_chat_client import (
    ConcurrentSessionError,
    NotConnectedError,
)
from secbaas.community.core.service.bot_run._session_state import SessionState
from tests.utils.chat_transport import make_chat_client

from ._async_chat_test_support import (
    mock_bot_ws as mock_bot_ws,
)
from ._async_chat_test_support import (
    mock_bot_ws_instance as mock_bot_ws_instance,
)


class TestSameSessionFailFast:
    @pytest.mark.asyncio
    async def test_same_key_send_message_fails_fast_without_corrupting_active_state(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """同一 sessionKey 已有在途请求时立即抛 ConcurrentSessionError，不影响在途请求。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def slow_first_send(*args, **kwargs):
            first_entered.set()
            await release_first.wait()
            sk = kwargs["session_key"]
            state = client._sessions.get(sk)
            if state:
                state.content = "first response"
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = slow_first_send

        t1 = asyncio.create_task(client.send_message("first", session_key="same-key"))
        await asyncio.wait_for(first_entered.wait(), timeout=2.0)

        active_state = client._sessions["same-key"]
        assert client.has_active_sessions is True
        assert client.active_session_count == 1

        with pytest.raises(
            ConcurrentSessionError,
            match="Concurrent request on active session_key=same-key",
        ):
            await client.send_message("second", session_key="same-key")

        # 快速失败不会覆盖或清理正在执行的 session state
        assert client._sessions.get("same-key") is active_state

        release_first.set()
        result = await t1
        assert result.ok
        assert result.content == "first response"
        assert result.agent_payloads == []
        assert "same-key" not in client._sessions
        assert client.has_active_sessions is False
        assert client.active_session_count == 0

    @pytest.mark.asyncio
    async def test_same_key_stream_fails_fast(self, mock_bot_ws, mock_bot_ws_instance):
        """同一 sessionKey 并发调用 send_message_stream 立即抛 ConcurrentSessionError。"""
        from secbaas.community.api.sse import StreamChunk

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def slow_stream_send(*args, **kwargs):
            first_entered.set()
            await release_first.wait()
            state = client._sessions.get(kwargs["session_key"])
            if state and state.stream_queue:
                state.stream_queue.put_nowait(StreamChunk(type="final", content="done"))
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = slow_stream_send

        async def collect_first():
            return [
                chunk
                async for chunk in client.send_message_stream(
                    "first", session_key="same-key"
                )
            ]

        t1 = asyncio.create_task(collect_first())
        await asyncio.wait_for(first_entered.wait(), timeout=2.0)

        with pytest.raises(
            ConcurrentSessionError,
            match="Concurrent request on active session_key=same-key",
        ):
            async for _ in client.send_message_stream("second", session_key="same-key"):
                pass

        release_first.set()
        chunks = await t1
        assert len(chunks) == 1
        assert chunks[0].content == "done"
        assert "same-key" not in client._sessions

    @pytest.mark.asyncio
    async def test_same_key_allowed_after_previous_completes(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """前一个请求结束后，同一 sessionKey 的下一次请求可以正常执行。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        turn = 0

        async def instant_send(*args, **kwargs):
            nonlocal turn
            turn += 1
            state = client._sessions.get(kwargs["session_key"])
            if state:
                state.content = f"reply-{turn}"
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = instant_send

        r1 = await client.send_message("first", session_key="same-key")
        r2 = await client.send_message("second", session_key="same-key")
        assert r1.ok and r1.content == "reply-1"
        assert r2.ok and r2.content == "reply-2"
        assert client._sessions == {}

    @pytest.mark.asyncio
    async def test_different_keys_run_in_parallel_without_semaphore(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """不同 sessionKey 的请求可并发执行，不再受单连接信号量限制。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        all_entered = asyncio.Event()
        entered = 0

        async def parallel_send(*args, **kwargs):
            nonlocal entered
            entered += 1
            if entered == 5:
                all_entered.set()
            await asyncio.wait_for(all_entered.wait(), timeout=2.0)
            state = client._sessions.get(kwargs["session_key"])
            if state:
                state.content = kwargs["session_key"]
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = parallel_send

        tasks = [
            asyncio.create_task(client.send_message(f"msg{i}", session_key=f"sess-{i}"))
            for i in range(5)
        ]
        results = await asyncio.gather(*tasks)
        assert [r.content for r in results] == [f"sess-{i}" for i in range(5)]
        assert all(r.ok for r in results)
        assert client._sessions == {}

    @pytest.mark.asyncio
    async def test_finally_only_pops_own_session_state(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """finally 块按对象身份校验，不会误删同 key 下被替换的新 SessionState。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        replacement = SessionState()

        async def replace_and_complete(*args, **kwargs):
            sk = kwargs["session_key"]
            own_state = client._sessions[sk]
            client._sessions[sk] = replacement
            own_state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = replace_and_complete

        await client.send_message("msg", session_key="sk-1")
        assert client._sessions.get("sk-1") is replacement


class TestReconnection:
    @pytest.mark.asyncio
    async def test_is_reconnecting_property(self, mock_bot_ws, mock_bot_ws_instance):
        """is_reconnecting 初始为 False。"""

        client = make_chat_client(uri="ws://host/ws")
        assert client.is_reconnecting is False

    @pytest.mark.asyncio
    async def test_max_retries_zero_disables_reconnect(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """max_retries=0 时不启动重连监控任务。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws", max_retries=0)
        await client.connect()
        assert client._reconnect_monitor is None

    @pytest.mark.asyncio
    async def test_max_retries_nonzero_starts_reconnect_monitor(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """max_retries>0 时启动重连监控任务。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws", max_retries=1)
        await client.connect()
        assert client._reconnect_monitor is not None
        assert not client._reconnect_monitor.done()

        await client.close()

    @pytest.mark.asyncio
    async def test_close_sets_intentionally_closed(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """close() 设置 _closed_intentionally=True 并取消重连监控。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws", max_retries=2)
        await client.connect()
        monitor = client._reconnect_monitor
        assert monitor is not None

        await client.close()
        assert client._closed_intentionally is True
        assert monitor.cancelled() or monitor.done()


class TestInitParams:
    def test_default_params(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        assert client._max_retries == 1
        assert client._retry_base_backoff == 0.5
        assert client._sessions == {}
        assert client.has_active_sessions is False
        assert client.active_session_count == 0
        assert not hasattr(client, "_concurrency_sem")
        assert not hasattr(client, "_condition")
        assert not hasattr(client, "_active_sessions")

    def test_custom_retry_params(self, mock_bot_ws):

        client = make_chat_client(
            uri="ws://host/ws",
            max_retries=3,
            retry_base_backoff=1.0,
        )
        assert client._max_retries == 3
        assert client._retry_base_backoff == 1.0

    @pytest.mark.asyncio
    async def test_close_clears_sessions(self, mock_bot_ws, mock_bot_ws_instance):
        """关闭时清理所有 session state。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        client._sessions["s1"] = SessionState()
        client._sessions["s2"] = SessionState()
        assert client.active_session_count == 2

        await client.close()
        assert client._sessions == {}
        assert client.has_active_sessions is False
        assert client.active_session_count == 0


class TestNotConnectedError:
    @pytest.mark.asyncio
    async def test_send_message_raises_not_connected(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """send_message raises NotConnectedError when not connected."""

        client = make_chat_client(uri="ws://host/ws")
        with pytest.raises(NotConnectedError, match="Not connected"):
            await client.send_message("Hi", session_key="s1")

    @pytest.mark.asyncio
    async def test_inject_message_raises_not_connected(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """inject_message raises NotConnectedError when not connected."""

        client = make_chat_client(uri="ws://host/ws")
        with pytest.raises(NotConnectedError, match="Not connected"):
            await client.inject_message("Hi", session_key="s1")


class TestInjectMessageConcurrency:
    @pytest.mark.asyncio
    async def test_inject_runs_concurrently(self, mock_bot_ws, mock_bot_ws_instance):
        """inject_message 不受信号量限制，可并发执行。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        call_count = 0

        async def count_inject(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return {"ok": True}

        mock_bot_ws_instance.chat_inject.side_effect = count_inject

        await asyncio.gather(
            client.inject_message("m1", session_key="s1"),
            client.inject_message("m2", session_key="s2"),
            client.inject_message("m3", session_key="s3"),
        )
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_inject_allowed_while_same_session_send_is_active(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """同一 sessionKey 上有在途 send_message 时，inject_message 仍可正常发送。"""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }
        mock_bot_ws_instance.has_running_runs = False

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_send(*args, **kwargs):
            entered.set()
            await release.wait()
            state = client._sessions.get(kwargs["session_key"])
            if state:
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = slow_send

        t1 = asyncio.create_task(client.send_message("hello", session_key="s1"))
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        await client.inject_message("context", session_key="s1")
        mock_bot_ws_instance.chat_inject.assert_called_once()

        release.set()
        await t1
