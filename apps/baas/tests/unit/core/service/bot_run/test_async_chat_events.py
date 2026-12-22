"""test async chat events; focused regression tests and fixtures."""

import asyncio

import pytest

from secbaas.community.core.service.bot_run._ws_failure import event_dict
from tests.utils.chat_transport import make_chat_client

from ._async_chat_test_support import (
    _TEST_SESSION_KEY,
    _setup_session_state,
)
from ._async_chat_test_support import (
    mock_bot_ws as mock_bot_ws,
)
from ._async_chat_test_support import (
    mock_bot_ws_instance as mock_bot_ws_instance,
)


class TestOnChat:
    @pytest.mark.asyncio
    async def test_on_chat_delta_state(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "delta",
                "message": {"content": [{"text": "partial response"}]},
            }
        )
        await asyncio.sleep(0)
        assert state.content == "partial response"
        assert state.state == ""
        assert state.chat_complete.is_set() is False

    @pytest.mark.asyncio
    async def test_on_chat_final_state(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "final",
                "message": {"content": [{"text": "complete response"}]},
            }
        )
        await asyncio.sleep(0)
        assert state.state == "final"
        assert state.content == "complete response"
        assert state.chat_complete.is_set() is True

    @pytest.mark.asyncio
    async def test_on_chat_ignores_inject_run_id_final_state(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "runId": "inject-3678aa1a-4fac-45cf-b181-8430342c661a",
                "state": "final",
                "message": {"content": [{"text": "[BCS Group Context] leaked"}]},
            }
        )
        await asyncio.sleep(0)
        assert state.state == ""
        assert state.content == ""
        assert state.chat_complete.is_set() is False
        assert state.stream_queue.empty() is True

    @pytest.mark.asyncio
    async def test_on_chat_error_state(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "error",
                "errorMessage": "LLM is trying to invoke a non-exist tool",
            }
        )
        await asyncio.sleep(0)
        assert state.state == "error"
        assert state.chat_complete.is_set() is True

    @pytest.mark.asyncio
    async def test_on_chat_aborted_settles_and_emits_terminal(self, mock_bot_ws):
        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()
        client._on_chat({"sessionKey": _TEST_SESSION_KEY, "state": "aborted"})
        await asyncio.sleep(0)
        assert state.state == "aborted"
        assert state.chat_complete.is_set()
        chunk = state.stream_queue.get_nowait()
        assert chunk.type == "aborted"
        client._on_chat({"sessionKey": _TEST_SESSION_KEY, "state": "final"})
        assert state.state == "aborted"

    @pytest.mark.asyncio
    async def test_on_chat_unknown_state(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "thinking",
                "message": {"content": [{"text": "thinking..."}]},
            }
        )
        await asyncio.sleep(0)
        assert state.state == ""
        assert state.content == ""
        assert state.chat_complete.is_set() is False

    @pytest.mark.asyncio
    async def test_on_chat_empty_content(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "final",
                "message": {"content": []},
            }
        )
        await asyncio.sleep(0)
        assert state.state == "final"
        assert state.content == ""
        assert state.chat_complete.is_set() is True


class TestOnAgent:
    @pytest.mark.asyncio
    async def test_on_agent_tool_result_appends(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "tool",
            "data": {"phase": "result", "tool": "search"},
        }
        client._on_agent(payload)
        assert len(state.agent_payloads) == 1
        assert state.agent_payloads[0] == payload
        assert state.last_stream_is_assistant is False

    @pytest.mark.asyncio
    async def test_on_agent_tool_non_result_ignored(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "tool",
            "data": {"phase": "start", "tool": "search"},
        }
        client._on_agent(payload)
        assert len(state.agent_payloads) == 0

    @pytest.mark.asyncio
    async def test_on_agent_assistant_appends(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "assistant",
            "data": {"content": "Hello"},
        }
        client._on_agent(payload)
        assert len(state.agent_payloads) == 1
        assert state.agent_payloads[0] == payload
        assert state.last_stream_is_assistant is True

    @pytest.mark.asyncio
    async def test_on_agent_assistant_replaces_on_consecutive(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        first = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "assistant",
            "data": {"content": "First"},
        }
        second = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "assistant",
            "data": {"content": "Second"},
        }

        client._on_agent(first)
        assert len(state.agent_payloads) == 1

        client._on_agent(second)
        assert len(state.agent_payloads) == 1
        assert state.agent_payloads[0] == second
        assert state.last_stream_is_assistant is True

    @pytest.mark.asyncio
    async def test_on_agent_lifecycle_end_sets_event(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "lifecycle",
            "data": {"phase": "end"},
        }
        client._on_agent(payload)
        await asyncio.sleep(0)
        assert state.agent_complete.is_set() is True
        assert state.last_stream_is_assistant is False

    @pytest.mark.asyncio
    async def test_on_agent_lifecycle_non_end_ignored(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "lifecycle",
            "data": {"phase": "start"},
        }
        client._on_agent(payload)
        assert state.agent_complete.is_set() is False
        assert state.last_stream_is_assistant is False

    @pytest.mark.asyncio
    async def test_on_agent_unknown_stream_resets_assistant(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        state.last_stream_is_assistant = True

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "stream": "unknown",
            "data": {},
        }
        client._on_agent(payload)
        assert state.last_stream_is_assistant is False

    @pytest.mark.asyncio
    async def test_on_agent_final_sets_complete_events(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "state": "final",
            "message": {
                "content": [{"type": "text", "text": "agent final text"}],
            },
        }
        client._on_agent(payload)

        assert state.state == "final"
        assert state.agent_complete.is_set()
        assert state.chat_complete.is_set()
        assert state.content == "agent final text"

        chunk = state.stream_queue.get_nowait()
        assert chunk.type == "final"
        assert chunk.content == "agent final text"

    @pytest.mark.asyncio
    async def test_on_agent_final_empty_message(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()

        payload = {
            "sessionKey": _TEST_SESSION_KEY,
            "state": "final",
            "message": {},
        }
        client._on_agent(payload)

        assert state.state == "final"
        assert state.agent_complete.is_set()
        assert state.chat_complete.is_set()
        assert state.content == ""

        chunk = state.stream_queue.get_nowait()
        assert chunk.type == "final"
        assert chunk.content == ""


def test_event_dict_passes_dict_values_through():
    value = {"phase": "end"}
    assert event_dict({"data": value}, "data") is value


def test_event_dict_missing_or_non_dict_value_yields_empty_dict():
    assert event_dict({"stream": "lifecycle"}, "data") == {}
    assert event_dict({"data": "phase=end"}, "data") == {}
    assert event_dict({"message": "text"}, "message") == {}


class TestOnAgentMalformedPayloadShapes:
    """Regression: engine frames may omit `data` or send non-dict payloads.

    Production evidence: agent event frames such as
    {'runId', 'sessionKey', 'seq', 'stream': 'lifecycle', 'ts'} arrive with
    no `data` sub-object (or with `phase` hoisted to the top level). The
    former string default `payload.get("data", "{}")` raised
    "'str' object has no attribute 'get'" inside `_on_agent`, surfacing as
    the online error "Event handler error for 'agent': ...".
    """

    @pytest.mark.asyncio
    async def test_on_agent_lifecycle_missing_data_is_noop(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_agent(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "seq": 4,
                "stream": "lifecycle",
                "ts": 1797821587674,
            }
        )
        await asyncio.sleep(0)
        # A frame without `data` carries no phase: it must not complete.
        assert state.agent_complete.is_set() is False
        assert state.last_stream_is_assistant is False

    @pytest.mark.asyncio
    async def test_on_agent_lifecycle_string_data_ignored(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_agent(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "stream": "lifecycle",
                "data": "phase=end",
            }
        )
        # A non-dict `data` cannot carry a phase; nothing may be set.
        assert state.agent_complete.is_set() is False

    @pytest.mark.asyncio
    async def test_on_agent_tool_missing_data_ignored(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_agent(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "stream": "tool",
            }
        )
        # Missing `data` must not append a tool result payload.
        assert state.agent_payloads == []
        assert state.last_stream_is_assistant is False

    @pytest.mark.asyncio
    async def test_on_agent_tool_string_data_ignored(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)

        client._on_agent(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "stream": "tool",
                "data": "searching",
            }
        )
        assert state.agent_payloads == []

    @pytest.mark.asyncio
    async def test_on_agent_final_string_message_completes_empty(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()

        client._on_agent(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "final",
                "message": "agent finished",
            }
        )
        # A non-dict `message` has no content; completion still applies
        # with empty text, matching the missing-message behavior.
        assert state.state == "final"
        assert state.agent_complete.is_set()
        assert state.chat_complete.is_set()
        assert state.content == ""

    @pytest.mark.asyncio
    async def test_on_chat_string_message_reports_empty_text(self, mock_bot_ws):

        client = make_chat_client(uri="ws://host/ws")
        state = _setup_session_state(client)
        state.stream_queue = asyncio.Queue()

        client._on_chat(
            {
                "sessionKey": _TEST_SESSION_KEY,
                "state": "delta",
                "message": "partial response",
                "delta": "chunk",
            }
        )
        await asyncio.sleep(0)
        assert state.content == ""
        assert state.chat_complete.is_set() is False


class TestIntegration:
    @pytest.mark.asyncio
    async def test_full_send_message_flow(self, mock_bot_ws, mock_bot_ws_instance):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def simulate_chat_response(*args, **kwargs):
            sk = kwargs["session_key"]
            client._on_chat(
                {
                    "sessionKey": sk,
                    "state": "delta",
                    "message": {"content": [{"text": "partial"}]},
                }
            )
            client._on_chat(
                {
                    "sessionKey": sk,
                    "state": "final",
                    "message": {"content": [{"text": "full response"}]},
                }
            )
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = simulate_chat_response

        result = await client.send_message("Hello!")
        assert result.ok
        assert result.content == "full response"

    @pytest.mark.asyncio
    async def test_send_message_with_agent_events(
        self, mock_bot_ws, mock_bot_ws_instance
    ):

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def simulate_with_agent(*args, **kwargs):
            sk = kwargs["session_key"]
            tool_payload = {
                "sessionKey": sk,
                "stream": "tool",
                "data": {"phase": "result", "name": "search"},
            }
            client._on_agent(tool_payload)
            client._on_chat(
                {
                    "sessionKey": sk,
                    "state": "final",
                    "message": {"content": [{"text": "done"}]},
                }
            )
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = simulate_with_agent

        result = await client.send_message("Hello!")
        assert result.ok
        assert result.content == "done"
        assert len(result.agent_payloads) == 1
        assert result.agent_payloads[0]["stream"] == "tool"
        assert result.agent_payloads[0]["data"]["phase"] == "result"

    @pytest.mark.asyncio
    async def test_concurrent_sends_with_different_keys(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        import asyncio

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def slow_chat_send(*args, **kwargs):
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = slow_chat_send

        async def send_msg_1():
            return await client.send_message(
                "msg1", session_key="sess-1", wait_result=False
            )

        async def send_msg_2():
            return await client.send_message(
                "msg2", session_key="sess-2", wait_result=False
            )

        results = await asyncio.gather(send_msg_1(), send_msg_2())
        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_concurrent_sends_same_key_raises(
        self, mock_bot_ws, mock_bot_ws_instance
    ):
        """同 sessionKey 并发发送立即抛 ConcurrentSessionError（快速失败）。"""
        import asyncio

        from secbaas.community.core.service.bot_run._async_chat_client import (
            ConcurrentSessionError,
        )

        mock_bot_ws_instance.connect.return_value = {
            "server": {"host": "srv"},
            "features": {},
        }

        client = make_chat_client(uri="ws://host/ws")
        await client.connect()

        async def never_complete(*args, **kwargs):
            # 模拟一个永远不完成的发送（不设置 chat_complete）
            await asyncio.sleep(10)
            return {"ok": True}

        mock_bot_ws_instance.chat_send.side_effect = never_complete

        async def send_msg():
            return await client.send_message("msg", session_key="same-key")

        t1 = asyncio.create_task(send_msg())
        await asyncio.sleep(0.01)  # 让 t1 开始

        with pytest.raises(
            ConcurrentSessionError,
            match="Concurrent request on active session_key=same-key",
        ):
            await client.send_message("msg", session_key="same-key")

        t1.cancel()
        try:
            await t1
        except (asyncio.CancelledError, Exception):
            pass
