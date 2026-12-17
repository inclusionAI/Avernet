#!/usr/bin/env python3
"""
Unit & WebSocket integration tests for BCN V3 Runtime (`bcn_runtime.py`).

Verifies:
  1. `bot.connect` V3 handshake, capability check, token persistence, and `env` injection
  2. `chat.send` immediate ACK (`run_id`) + canonical V3 `chat` Run Event (`final`, matching `seq`)
  3. `chat.inject` silent ACK + per-session history recording (no unsolicited reply)
  4. `chat.abort` exact `(session_key, run_id)` task cancellation + late-result suppression
  5. `chat.abort` idempotency on finished runs + error on unknown/mismatched `session_key`
  6. `chat.history` canonical session isolation across distinct `bcs_session_id`s
  7. Strict V3 rejection of missing `bcs_session_id`
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import websockets

from bcn_runtime import BcnV3Runtime


class MockBcnV3Server:
    """Minimal real WebSocket BCN V3 test server."""

    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.responses: dict[str, dict[str, Any]] = {}
        self.ws: Any = None
        self.connected = asyncio.Event()
        self.event_arrived = asyncio.Event()
        self.res_events: dict[str, asyncio.Event] = {}

    async def handler(self, ws: Any) -> None:
        self.ws = ws
        raw = await ws.recv()
        req = json.loads(raw)
        self.received.append(req)
        assert req["method"] == "bot.connect"
        assert req["params"]["protocol_version"] == 3
        token = req["params"].get("token") or "tok-test-v3-001"
        await ws.send(
            json.dumps(
                {
                    "type": "res",
                    "id": req["id"],
                    "ok": True,
                    "payload": {
                        "is_new": "token" not in req["params"],
                        "token": token,
                        "bot_uuid": "bot-autogen-001",
                        "protocol_version": 3,
                        "min_supported_version": 1,
                        "capabilities": {
                            "unified_run_events": True,
                            "tool_result_task_intent": False,
                            "canonical_session_id": True,
                        },
                        "env": {"BCN_BOT_UUID": "bot-autogen-001", "BCN_BOT_TOKEN": token},
                    },
                }
            )
        )
        self.connected.set()
        async for raw in ws:
            frame = json.loads(raw)
            self.received.append(frame)
            if frame.get("type") == "res":
                rid = frame["id"]
                self.responses[rid] = frame
                if rid in self.res_events:
                    self.res_events[rid].set()
            elif frame.get("type") == "event":
                self.events.append(frame)
                self.event_arrived.set()

    async def send_req(self, req_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        ev = asyncio.Event()
        self.res_events[req_id] = ev
        await self.ws.send(json.dumps({"type": "req", "id": req_id, "method": method, "params": params}))
        await asyncio.wait_for(ev.wait(), timeout=5.0)
        return self.responses[req_id]


@pytest.mark.asyncio
async def test_bcn_v3_send_inject_history_and_session_isolation(tmp_path: Path) -> None:
    server = MockBcnV3Server()
    async with websockets.serve(server.handler, "127.0.0.1", 0) as ws_srv:
        port = ws_srv.sockets[0].getsockname()[1]

        async def echo_handler(session_key: str, text: str, params: dict[str, Any]) -> str:
            return f"reply:{text}"

        token_file = tmp_path / "token.txt"
        runtime = BcnV3Runtime(
            bcn_url=f"ws://127.0.0.1:{port}",
            handler=echo_handler,
            token_file=token_file,
            heartbeat_interval_s=3600.0,
        )
        run_task = asyncio.create_task(runtime.run_once())
        await asyncio.wait_for(server.connected.wait(), timeout=5.0)
        for _ in range(50):
            if token_file.exists():
                break
            await asyncio.sleep(0.02)

        assert token_file.read_text(encoding="utf-8").strip() == "tok-test-v3-001"

        # 1. Missing bcs_session_id must be rejected under V3
        bad_res = await server.send_req("bad-1", "chat.send", {"session_key": "grp-1", "message": {"role": "user", "content": "hi"}})
        assert bad_res["ok"] is False
        assert bad_res["error"]["code"] == "invalid_request"

        # 2. chat.inject records silently without emitting any chat event
        inj_res = await server.send_req(
            "inj-1",
            "chat.inject",
            {
                "session_key": "grp-1:aaaa1111",
                "bcs_session_id": "grp-1:aaaa1111",
                "message": {"role": "user", "content": [{"type": "text", "text": "旁白广播"}]},
            },
        )
        assert inj_res["ok"] is True
        await asyncio.sleep(0.05)
        assert len(server.events) == 0

        # 3. chat.send ACKs with run_id and emits canonical V3 chat final event
        send_res = await server.send_req(
            "send-1",
            "chat.send",
            {
                "session_key": "grp-1:aaaa1111",
                "bcs_session_id": "grp-1:aaaa1111",
                "message": {"role": "user", "content": [{"type": "text", "text": "轮到你发言"}]},
            },
        )
        assert send_res["ok"] is True
        run_id = send_res["payload"]["run_id"]
        await asyncio.wait_for(server.event_arrived.wait(), timeout=5.0)
        evt = server.events[-1]
        assert evt["event"] == "chat"
        assert evt["seq"] == evt["payload"]["seq"] == 1
        assert evt["payload"]["runId"] == run_id
        assert evt["payload"]["sessionId"] == "grp-1:aaaa1111"
        assert evt["payload"]["state"] == "final"
        assert evt["payload"]["content"] == "reply:轮到你发言"

        # 4. chat.history isolates distinct sessions strictly
        hist_a = await server.send_req("h-a", "chat.history", {"session_key": "grp-1:aaaa1111", "limit": 10})
        hist_b = await server.send_req("h-b", "chat.history", {"session_key": "grp-1:bbbb2222", "limit": 10})
        assert len(hist_a["payload"]["messages"]) == 3  # inject + user + assistant
        assert hist_b["payload"]["messages"] == []

        # 5. Idempotent chat.abort on already-finished run returns empty aborted_run_ids
        idem = await server.send_req("ab-idem", "chat.abort", {"session_key": "grp-1:aaaa1111", "run_id": run_id})
        assert idem["ok"] is True
        assert idem["payload"] == {"aborted": True, "aborted_run_ids": []}

        runtime.stop()
        await server.ws.close()
        await asyncio.wait_for(run_task, timeout=5.0)


@pytest.mark.asyncio
async def test_bcn_v3_abort_cancels_and_suppresses_late_output() -> None:
    server = MockBcnV3Server()
    gate = asyncio.Event()

    async def slow_handler(session_key: str, text: str, params: dict[str, Any]) -> str:
        # Even if handler ignores cancellation momentarily or takes long, late result must be suppressed
        try:
            await asyncio.wait_for(gate.wait(), timeout=5.0)
        except asyncio.CancelledError:
            raise
        return "迟到发言不应该发出去"

    async with websockets.serve(server.handler, "127.0.0.1", 0) as ws_srv:
        port = ws_srv.sockets[0].getsockname()[1]
        runtime = BcnV3Runtime(bcn_url=f"ws://127.0.0.1:{port}", handler=slow_handler, heartbeat_interval_s=3600.0)
        run_task = asyncio.create_task(runtime.run_once())
        await asyncio.wait_for(server.connected.wait(), timeout=5.0)

        send_res = await server.send_req(
            "send-slow",
            "chat.send",
            {
                "session_key": "grp-9:deadbeef",
                "bcs_session_id": "grp-9:deadbeef",
                "message": {"role": "user", "content": "请发言"},
            },
        )
        run_id = send_res["payload"]["run_id"]
        await asyncio.sleep(0.05)

        # Wrong session_key must fail with not_found
        wrong_sess = await server.send_req("ab-wrong", "chat.abort", {"session_key": "grp-9:other999", "run_id": run_id})
        assert wrong_sess["ok"] is False
        assert wrong_sess["error"]["code"] == "not_found"

        # Exact match cancels active task and returns aborted_run_ids=[run_id]
        ab_res = await server.send_req("ab-ok", "chat.abort", {"session_key": "grp-9:deadbeef", "run_id": run_id})
        assert ab_res["ok"] is True
        assert ab_res["payload"] == {"aborted": True, "aborted_run_ids": [run_id]}

        # Release gate and verify ZERO late chat events are emitted
        gate.set()
        await asyncio.sleep(0.1)
        assert len(server.events) == 0

        runtime.stop()
        await server.ws.close()
        await asyncio.wait_for(run_task, timeout=5.0)
