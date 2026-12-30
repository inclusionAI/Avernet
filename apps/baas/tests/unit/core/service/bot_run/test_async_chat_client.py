"""test async chat client; focused regression tests and fixtures."""

import asyncio

import pytest

from tests.utils.chat_transport import make_chat_client

from ._async_chat_test_support import (
    _setup_session_state,
)
from ._async_chat_test_support import (
    mock_bot_ws as mock_bot_ws,
)
from ._async_chat_test_support import (
    mock_bot_ws_instance as mock_bot_ws_instance,
)


class TestInit:
    def test_defaults_auto_generates_client_id(self, mock_bot_ws):

        client = make_chat_client(uri="ws://localhost/ws")
        assert client.uri == "ws://localhost/ws"
        assert client._chat_transport.client_id.startswith("client-")
        assert len(client._chat_transport.client_id) == len("client-") + 8
        assert client._chat_transport.client_version == "1.0.0"
        assert client._chat_transport.headers == {}
        assert client.verbose is False

    def test_custom_params(self, mock_bot_ws):

        client = make_chat_client(
            uri="wss://host/ws",
            client_id="my-custom-id",
            client_version="2.0.0",
            verbose=True,
        )
        assert client.uri == "wss://host/ws"
        assert client._chat_transport.client_id == "my-custom-id"
        assert client._chat_transport.client_version == "2.0.0"
        assert client.verbose is True

    def test_header_passthrough(self, mock_bot_ws):

        headers = {"Cookie": "session=abc123", "X-Custom": "val"}
        client = make_chat_client(uri="ws://host/ws", headers=headers)
        assert client._chat_transport.headers == headers

    def test_empty_headers_defaults_to_empty_dict(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        assert client._chat_transport.headers == {}

    def test_internal_state_initialized(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        assert client._chat_transport._client is None
        # 纯 async 版本无 _loop 属性
        assert not hasattr(client, "_loop")
        assert client._sessions == {}
        assert client.has_active_sessions is False
        assert client.active_session_count == 0


class TestConnect:
    @pytest.mark.asyncio
    async def test_connect_success(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "myserver"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        result = await client.connect()

        mock_bot_ws.assert_called_once_with(
            uri="ws://host/ws",
            client_id=client._chat_transport.client_id,
            client_version="1.0.0",
            headers={},
        )
        mock_bot_ws_instance.on_event.assert_any_call("chat", client._on_chat)
        mock_bot_ws_instance.on_event.assert_any_call("agent", client._on_agent)
        assert result["server"]["host"] == "myserver"
        assert client._chat_transport._client is mock_bot_ws_instance

    @pytest.mark.asyncio
    async def test_connect_error_propagation(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.side_effect = RuntimeError("Connection refused")

        client = make_chat_client(uri="ws://host/ws")
        with pytest.raises(RuntimeError, match="Connection refused"):
            await client.connect()

    @pytest.mark.asyncio
    async def test_connect_bare_timeout_propagates(
        self, mock_bot_ws, mock_bot_ws_instance, caplog
    ):
        """传输层抛裸 TimeoutError（空文案）时不应被吞掉或转译为成功；诊断日志
        带异常类型名且用 ``<no message>`` 兜底空尾，避免线上 "Connect failed: "
        无法分诊（DIMA 371）。
        """
        import logging

        mock_bot_ws_instance.connect.side_effect = TimeoutError()

        client = make_chat_client(uri="ws://host/ws")
        with caplog.at_level(logging.ERROR, logger="core-bot-run"):
            with pytest.raises(TimeoutError):
                await client.connect()

        # 诊断日志包含异常类型名，且空文案不会写出空尾 "Connect failed: "
        record = next(
            r
            for r in caplog.records
            if r.levelno == logging.ERROR and "Connect failed" in r.getMessage()
        )
        assert "TimeoutError" in record.getMessage()
        assert "<no message>" in record.getMessage()

    @pytest.mark.asyncio
    async def test_connect_already_connected_raises(
        self, mock_bot_ws, mock_bot_ws_instance
    ):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        with pytest.raises(RuntimeError, match="Already connected"):
            await client.connect()

    @pytest.mark.asyncio
    async def test_connect_calls_underlying_connect(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """Verify connect() directly awaits BotWebSocketClient.connect."""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        # 直接 await，不再通过 run_in_executor
        mock_bot_ws_instance.connect.assert_called_once()

    @pytest.mark.asyncio
    async def test_connect_verbose_logs(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "mysrv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws", verbose=True)
        await client.connect()
        assert client._chat_transport._client is mock_bot_ws_instance


class TestSendMessage:
    @pytest.mark.asyncio
    async def test_send_message_success(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def fire_chat_complete(*args, **kwargs):
            sk = kwargs["session_key"]
            state = client._sessions.get(sk)
            if state:
                state.content = "Hello, world!"
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = fire_chat_complete

        result = await client.send_message("Hi there")
        assert result.ok
        assert result.content == "Hello, world!"
        assert result.agent_payloads == []

    @pytest.mark.asyncio
    async def test_send_message_wait_result_false(
        self, mock_bot_ws, mock_bot_ws_instance
    ):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        result = await client.send_message("Hi", wait_result=False, timeout=5)
        assert result.ok
        assert result.content == ""
        assert result.agent_payloads == []
        mock_bot_ws_instance.chat_send.assert_called_once()
        # fire-and-forget：不把调用方等待超时下发给引擎当 run 超时
        call_kwargs = mock_bot_ws_instance.chat_send.call_args[1]
        assert call_kwargs["timeout_ms"] is None

    @pytest.mark.asyncio
    async def test_send_message_wait_result_true_passes_engine_timeout(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def fire_chat_complete(*args, **kwargs):
            sk = kwargs["session_key"]
            state = client._sessions.get(sk)
            if state:
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = fire_chat_complete

        await client.send_message("Hi", timeout=5)
        call_kwargs = mock_bot_ws_instance.chat_send.call_args[1]
        assert call_kwargs["timeout_ms"] == 5000

    @pytest.mark.asyncio
    async def test_send_message_with_auth_token(
        self, mock_bot_ws, mock_bot_ws_instance
    ):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def fire_chat_complete(*args, **kwargs):
            sk = kwargs["session_key"]
            state = client._sessions.get(sk)
            if state:
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = fire_chat_complete

        await client.send_message("Hi", auth_token="my-token")
        assert mock_bot_ws_instance.chat_send.call_count == 1
        call_kwargs = mock_bot_ws_instance.chat_send.call_args[1]
        assert call_kwargs["session_key"] is not None
        assert call_kwargs["message"] == "Hi"
        assert call_kwargs["auth_token"] == "my-token"

    @pytest.mark.asyncio
    async def test_send_message_raises_if_not_connected(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        from secbaas.community.core.service.bot_run._async_chat_client import (
            NotConnectedError,
        )

        client = make_chat_client(uri="ws://host/ws")
        with pytest.raises(
            NotConnectedError,
            match="Not connected",
        ):
            await client.send_message("Hi")

    @pytest.mark.asyncio
    async def test_send_message_with_session_key(
        self, mock_bot_ws, mock_bot_ws_instance
    ):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def fire_chat_complete(*args, **kwargs):
            sk = kwargs["session_key"]
            state = client._sessions.get(sk)
            if state:
                state.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = fire_chat_complete

        await client.send_message("Hi", session_key="my-session")
        call_kwargs = mock_bot_ws_instance.chat_send.call_args[1]
        assert call_kwargs["session_key"] == "my-session"
        assert call_kwargs["message"] == "Hi"
        assert call_kwargs["auth_token"] is None

    @pytest.mark.asyncio
    async def test_send_message_timeout(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        # Don't fire chat_complete — timeout will occur
        with pytest.raises(TimeoutError):
            await client.send_message("Hi", timeout=0.01)

    @pytest.mark.asyncio
    async def test_send_message_sequential_turns_use_fresh_state(
        self, mock_bot_ws, mock_bot_ws_instance
    ):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        sk = "reset-test-key"
        turn = 0

        async def fire_chat_complete(*args, **kwargs):
            nonlocal turn
            turn += 1
            s = client._sessions.get(kwargs["session_key"])
            if s:
                if turn == 1:
                    s.content = "old content"
                    s.agent_payloads = [{"old": "payload"}]
                    s.last_stream_is_assistant = True
                else:
                    assert s.content == ""
                    assert s.agent_payloads == []
                    assert s.last_stream_is_assistant is False
                    s.content = "new content"
                s.chat_complete.set()
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = fire_chat_complete

        first = await client.send_message("Hi 1", session_key=sk)
        assert first.ok
        assert first.content == "old content"
        assert first.agent_payloads == [{"old": "payload"}]
        assert sk not in client._sessions

        result = await client.send_message("Hi 2", session_key=sk)
        assert result.ok
        assert result.content == "new content"
        assert result.agent_payloads == []
        assert sk not in client._sessions


class TestClose:
    @pytest.mark.asyncio
    async def test_close_normal(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        client._sessions["s1"] = _setup_session_state(client, "s1")

        await client.close()
        mock_bot_ws_instance.close.assert_called_once()
        assert client._chat_transport._client is None
        assert client._sessions == {}
        assert client.has_active_sessions is False

    @pytest.mark.asyncio
    async def test_close_when_not_connected(self, mock_bot_ws, mock_bot_ws_instance):

        client = make_chat_client(uri="ws://host/ws")
        await client.close()
        mock_bot_ws_instance.close.assert_not_called()

    @pytest.mark.asyncio
    async def test_close_directly_awaits_underlying_close(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """close() directly awaits BotWebSocketClient.close(), no executor."""

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()
        await client.close()
        mock_bot_ws_instance.close.assert_called_once()
