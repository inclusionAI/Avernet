"""Loopback WebSocket transport tests for BCN V3 handshake and reconnect."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from websockets.asyncio.server import serve

from google_adk_player.config import Settings
from google_adk_player.domain import PlayerAnswer, PlayerTask
from google_adk_player.transport import Connection


class DummyPlayer:
    async def answer(self, task: PlayerTask) -> PlayerAnswer:
        return PlayerAnswer("我投1号", 1, 5, 2)


async def test_handshake_onboard_and_reconnect_preserve_identity(tmp_path: Path):
    received_connects: list[dict] = []
    onboard_tokens: list[str] = []
    conn_count = 0

    async def handler(ws):
        nonlocal conn_count
        conn_count += 1
        req = json.loads(await ws.recv())
        received_connects.append(req)
        await ws.send(
            json.dumps(
                {
                    "type": "res",
                    "id": req["id"],
                    "ok": True,
                    "payload": {
                        "is_new": conn_count == 1,
                        "token": "tok-test-123",
                        "bot_uuid": "bot-uuid-abc",
                        "protocol_version": 3,
                        "min_supported_version": 1,
                        "capabilities": {"unified_run_events": True, "canonical_session_id": True},
                    },
                }
            )
        )
        await asyncio.sleep(0.05)

    async def fake_onboard(settings: Settings, token: str) -> None:
        onboard_tokens.append(token)

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = Settings(
            base_url="https://api.example.com",
            api_key="sk-test",
            model="deepseek-chat",
            bcs_ws_url=f"ws://127.0.0.1:{port}/ws/bot",
            bcs_api_url=f"http://127.0.0.1:{port}",
            state_file=tmp_path / "identity.json",
        )
        connection = Connection(settings, DummyPlayer(), onboard_bot=fake_onboard)
        await connection.once()
        await connection.once()

    assert received_connects[0]["params"]["protocol_version"] == 3
    assert received_connects[0]["params"]["client_kind"] == "google-adk-undercover"
    assert "token" not in received_connects[0]["params"]
    assert received_connects[1]["params"]["token"] == "tok-test-123"
    assert onboard_tokens == ["tok-test-123", "tok-test-123"]


async def test_already_connected_raises_connection_error(tmp_path: Path):
    async def handler(ws):
        req = json.loads(await ws.recv())
        await ws.send(
            json.dumps(
                {
                    "type": "res",
                    "id": req["id"],
                    "ok": False,
                    "error": {"code": "already_connected", "message": "busy"},
                }
            )
        )

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = Settings(
            base_url="https://api.example.com",
            api_key="sk-test",
            model="deepseek-chat",
            bcs_ws_url=f"ws://127.0.0.1:{port}/ws/bot",
            bcs_api_url=f"http://127.0.0.1:{port}",
            state_file=tmp_path / "identity.json",
        )
        connection = Connection(settings, DummyPlayer())
        with pytest.raises(ConnectionError):
            await connection.once()
