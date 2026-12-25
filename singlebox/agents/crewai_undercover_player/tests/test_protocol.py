"""Mock WebSocket tests for BCN V3 handshake, chat.send/inject/abort, stale tasks, and seq."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from conftest import ScriptedCrewLLM, wrap_state_machine_task

from crewai_undercover_player.config import PlayerConfig
from crewai_undercover_player.identity import (
    BotIdentity,
    IdentityStore,
    OnboardProfile,
    default_onboard_profile,
    onboard_bot,
    set_bot_visibility,
)
from crewai_undercover_player.player import CrewAIUndercoverPlayer
from crewai_undercover_player.protocol import (
    BcnV3Client,
    CapabilityMismatchError,
    UnsupportedProtocolVersionError,
)


async def _start_mock_server(handler: Any) -> tuple[Any, str]:
    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}/ws/bot"


def _v3_connect_ok(
    req_id: str,
    *,
    is_new: bool = True,
    token: str = "tok-v3-001",
    bot_uuid: str = "bot-crewai-001",
    protocol_version: int = 3,
    unified_run_events: bool = True,
    canonical_session_id: bool = True,
    deprecation: dict[str, str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "is_new": is_new,
        "token": token,
        "bot_uuid": bot_uuid,
        "protocol_version": protocol_version,
        "min_supported_version": 1,
        "capabilities": {
            "unified_run_events": unified_run_events,
            "tool_result_task_intent": False,
            "canonical_session_id": canonical_session_id,
        },
        "env": {
            "BCN_BOT_UUID": bot_uuid,
            "BCN_BOT_TOKEN": token,
        },
    }
    if deprecation is not None:
        payload["deprecation"] = deprecation
    return {"type": "res", "id": req_id, "ok": True, "payload": payload}


@pytest.mark.asyncio
async def test_handshake_v3_onboard_chat_send_inject_history_and_heartbeat(tmp_path: Path) -> None:
    """Verify V3 handshake, onboard, chat.send final, chat.inject silent ACK, and history."""
    received_onboards: list[tuple[str, str, OnboardProfile]] = []
    received_visibility: list[tuple[str, str, str, str]] = []
    server_frames: list[dict[str, Any]] = []
    done_event = asyncio.Event()

    async def fake_onboard(api_url: str, token: str, profile: OnboardProfile) -> dict[str, Any]:
        received_onboards.append((api_url, token, profile))
        return {"bot_uuid": "bot-crewai-001", "onboarded": True, "name": profile.name}

    async def fake_visibility(
        api_url: str, bot_uuid: str, token: str, visibility: str
    ) -> dict[str, Any]:
        received_visibility.append((api_url, bot_uuid, token, visibility))
        return {"success": True, "data": {"bot_uuid": bot_uuid, "visibility": visibility}}

    async def server_handler(ws: Any) -> None:
        # 1. Handshake
        connect_req = json.loads(await ws.recv())
        server_frames.append(connect_req)
        assert connect_req["method"] == "bot.connect"
        assert connect_req["params"]["protocol_version"] == 3
        assert connect_req["params"]["client_kind"] == "crewai"
        await ws.send(json.dumps(_v3_connect_ok(connect_req["id"])))

        # 2. Invalid V3 chat.send (missing bcs_session_id) -> must reject
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "bad-send",
                    "method": "chat.send",
                    "params": {"session_key": "grp-1", "bcs_group_id": "grp-1", "message": "hi"},
                }
            )
        )
        bad_res = json.loads(await ws.recv())
        server_frames.append(bad_res)
        assert bad_res["id"] == "bad-send"
        assert bad_res["ok"] is False
        assert bad_res["error"]["code"] == "invalid_request"

        # 3. chat.inject -> silent ACK only, NO chat event, must NOT leak into agent prompt
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "inject-1",
                    "method": "chat.inject",
                    "params": {
                        "session_key": "grp-1:abcd1234",
                        "bcs_group_id": "grp-1",
                        "bcs_session_id": "grp-1:abcd1234",
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": "INJECT_SECRET_XYZ"}],
                        },
                    },
                }
            )
        )
        inject_res = json.loads(await ws.recv())
        server_frames.append(inject_res)
        assert inject_res == {"type": "res", "id": "inject-1", "ok": True, "payload": {}}

        # 4. Valid chat.send speech turn -> immediate ACK with run_id, then canonical V3 final event
        speech_prompt = wrap_state_machine_task(
            node_id="speak_2",
            display_name="2号发言",
            input_text="第1轮开场。",
            upstream_outputs=[("speak_1", "早上常会想来一口提提神。")],
            instruction=(
                "你是 2 号，你的词是【咖啡】。第 1 轮发言。"
                "输出一句话，不超过 25 字，描述你的词。"
            ),
        )
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "send-1",
                    "method": "chat.send",
                    "params": {
                        "session_key": "grp-1:abcd1234",
                        "bcs_group_id": "grp-1",
                        "bcs_session_id": "grp-1:abcd1234",
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": speech_prompt}],
                        },
                        "timeout_ms": 30000,
                    },
                }
            )
        )
        ack = json.loads(await ws.recv())
        server_frames.append(ack)
        assert ack["type"] == "res" and ack["id"] == "send-1" and ack["ok"] is True
        run_id = ack["payload"]["run_id"]
        assert run_id == "send-1"  # Echoes BCS delivery id for state-machine bot_run_context

        final_event = json.loads(await ws.recv())
        server_frames.append(final_event)
        assert final_event["type"] == "event"
        assert final_event["event"] == "chat"
        payload = final_event["payload"]
        assert payload["runId"] == run_id
        assert payload["sessionId"] == "grp-1:abcd1234"
        assert payload["state"] == "final"
        assert payload["seq"] == final_event["seq"] == 1
        assert payload["content"] == "下雨天堵在路上的时候最想它。"
        assert "bcsGroupId" not in payload
        assert "bcs_group_id" not in payload

        # 5. chat.history returns strictly session-scoped messages
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "hist-1",
                    "method": "chat.history",
                    "params": {"session_key": "grp-1:abcd1234", "limit": 10},
                }
            )
        )
        hist_res = json.loads(await ws.recv())
        server_frames.append(hist_res)
        assert hist_res["ok"] is True
        assert len(hist_res["payload"]["messages"]) == 3  # inject + send + final assistant

        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "hist-other",
                    "method": "chat.history",
                    "params": {"session_key": "grp-1:other999", "limit": 10},
                }
            )
        )
        hist_other = json.loads(await ws.recv())
        assert hist_other["payload"]["messages"] == []

        done_event.set()
        await asyncio.sleep(0.05)

    server, ws_url = await _start_mock_server(server_handler)
    try:
        config = PlayerConfig(
            bcs_ws_url=ws_url,
            bcs_api_url="http://127.0.0.1:21000",
            state_file=tmp_path / "identity.json",
            heartbeat_interval_sec=30.0,
            transcript_path=None,
        )
        llm = ScriptedCrewLLM(
            model="fake-crewai",
            responses=[{"speech": "下雨天堵在路上的时候最想它。"}],
        )
        player = CrewAIUndercoverPlayer(llm=llm)
        env_sink: dict[str, str] = {}
        client = BcnV3Client(
            config=config,
            player=player,
            onboard_fn=fake_onboard,
            visibility_fn=fake_visibility,
            env_sink=env_sink,
        )
        stop = asyncio.Event()
        runner = asyncio.create_task(client.run_once(stop_event=stop))
        await asyncio.wait_for(done_event.wait(), timeout=5.0)
        stop.set()
        await asyncio.wait_for(runner, timeout=5.0)

        assert env_sink == {"BCN_BOT_UUID": "bot-crewai-001", "BCN_BOT_TOKEN": "tok-v3-001"}
        assert len(received_onboards) == 1
        assert received_visibility == [
            ("http://127.0.0.1:21000", "bot-crewai-001", "tok-v3-001", "public")
        ]
        assert client.identity is not None and client.identity.onboarded is True
        assert client.metrics.handshakes_ok == 1
        assert client.metrics.final_events_sent == 1
        # Confirm chat.inject text was NEVER sent to CrewAI LLM
        assert "INJECT_SECRET_XYZ" not in str(llm.recorded_messages)
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_handshake_rejects_protocol_version_and_capability_mismatch(tmp_path: Path) -> None:
    """Reject non-V3 protocol_version and missing required V3 capabilities."""

    async def v2_server(ws: Any) -> None:
        req = json.loads(await ws.recv())
        await ws.send(json.dumps(_v3_connect_ok(req["id"], protocol_version=2)))

    server1, ws_url1 = await _start_mock_server(v2_server)
    try:
        client1 = BcnV3Client(
            config=PlayerConfig(
                bcs_ws_url=ws_url1, state_file=tmp_path / "id1.json", auto_onboard=False
            ),
            player=CrewAIUndercoverPlayer(llm=ScriptedCrewLLM(model="fake")),
        )
        with pytest.raises(UnsupportedProtocolVersionError):
            await client1.run_once()
    finally:
        server1.close()
        await server1.wait_closed()

    async def missing_cap_server(ws: Any) -> None:
        req = json.loads(await ws.recv())
        await ws.send(json.dumps(_v3_connect_ok(req["id"], canonical_session_id=False)))

    server2, ws_url2 = await _start_mock_server(missing_cap_server)
    try:
        client2 = BcnV3Client(
            config=PlayerConfig(
                bcs_ws_url=ws_url2, state_file=tmp_path / "id2.json", auto_onboard=False
            ),
            player=CrewAIUndercoverPlayer(llm=ScriptedCrewLLM(model="fake")),
        )
        with pytest.raises(CapabilityMismatchError):
            await client2.run_once()
    finally:
        server2.close()
        await server2.wait_closed()


@pytest.mark.asyncio
async def test_reconnect_preserves_token_and_handles_already_connected(tmp_path: Path) -> None:
    """Reconnect reuses saved token and backs off safely on already_connected."""
    connect_attempts: list[dict[str, Any]] = []
    reconnected_ok = asyncio.Event()

    async def server_handler(ws: Any) -> None:
        req = json.loads(await ws.recv())
        connect_attempts.append(req["params"])
        attempt = len(connect_attempts)
        if attempt == 1:
            await ws.send(json.dumps(_v3_connect_ok(req["id"], is_new=True, token="tok-persist-1")))
            await ws.close()
        elif attempt == 2:
            await ws.send(
                json.dumps(
                    {
                        "type": "res",
                        "id": req["id"],
                        "ok": False,
                        "error": {"code": "already_connected", "message": "old socket closing"},
                    }
                )
            )
            await ws.close()
        else:
            ok_frame = _v3_connect_ok(req["id"], is_new=False, token="tok-persist-1")
            await ws.send(json.dumps(ok_frame))
            reconnected_ok.set()
            await asyncio.sleep(0.2)

    server, ws_url = await _start_mock_server(server_handler)
    try:
        config = PlayerConfig(
            bcs_ws_url=ws_url,
            state_file=tmp_path / "id-reconnect.json",
            auto_onboard=False,
            reconnect_initial_sec=0.05,
            reconnect_max_sec=0.1,
        )
        client = BcnV3Client(
            config=config,
            player=CrewAIUndercoverPlayer(llm=ScriptedCrewLLM(model="fake")),
            identity_store=IdentityStore(config.state_file),
        )
        stop = asyncio.Event()
        runner = asyncio.create_task(client.run_forever(stop_event=stop))
        await asyncio.wait_for(reconnected_ok.wait(), timeout=5.0)
        stop.set()
        await asyncio.wait_for(runner, timeout=5.0)

        assert len(connect_attempts) == 3
        assert "token" not in connect_attempts[0]
        assert connect_attempts[1]["token"] == "tok-persist-1"
        assert connect_attempts[2]["token"] == "tok-persist-1"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_chat_abort_cancels_inflight_and_suppresses_late_or_partial_frames(
    tmp_path: Path,
) -> None:
    """chat.abort immediately cancels an in-flight run and guarantees zero late/partial events."""
    observed_events: list[dict[str, Any]] = []
    verified = asyncio.Event()

    async def server_handler(ws: Any) -> None:
        req = json.loads(await ws.recv())
        await ws.send(json.dumps(_v3_connect_ok(req["id"])))

        speech_prompt = wrap_state_machine_task(
            node_id="speak_2",
            display_name="2号发言",
            input_text="开局。",
            upstream_outputs=[],
            instruction=(
                "你是 2 号，你的词是【咖啡】。第 1 轮发言。"
                "输出一句话，不超过 25 字，描述你的词。"
            ),
        )
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "slow-send",
                    "method": "chat.send",
                    "params": {
                        "session_key": "grp-1:abort001",
                        "bcs_group_id": "grp-1",
                        "bcs_session_id": "grp-1:abort001",
                        "message": {"role": "user", "content": speech_prompt},
                    },
                }
            )
        )
        ack = json.loads(await ws.recv())
        run_id = ack["payload"]["run_id"]

        # Wrong session_key abort -> must error
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "abort-wrong-sess",
                    "method": "chat.abort",
                    "params": {"session_key": "grp-1:wrong999", "run_id": run_id},
                }
            )
        )
        wrong_res = json.loads(await ws.recv())
        assert wrong_res["ok"] is False
        assert wrong_res["error"]["code"] == "invalid_request"

        # Unknown run_id abort -> must error
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "abort-unknown",
                    "method": "chat.abort",
                    "params": {"session_key": "grp-1:abort001", "run_id": "run-does-not-exist"},
                }
            )
        )
        unknown_res = json.loads(await ws.recv())
        assert unknown_res["ok"] is False
        assert unknown_res["error"]["code"] == "not_found"

        # Exact abort on active run -> must cancel and return [run_id]
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "abort-ok",
                    "method": "chat.abort",
                    "params": {"session_key": "grp-1:abort001", "run_id": run_id},
                }
            )
        )
        abort_res = json.loads(await ws.recv())
        assert abort_res == {
            "type": "res",
            "id": "abort-ok",
            "ok": True,
            "payload": {"aborted": True, "aborted_run_ids": [run_id]},
        }

        # Idempotent second abort on already-terminal run -> empty aborted_run_ids
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "abort-repeat",
                    "method": "chat.abort",
                    "params": {"session_key": "grp-1:abort001", "run_id": run_id},
                }
            )
        )
        repeat_res = json.loads(await ws.recv())
        assert repeat_res == {
            "type": "res",
            "id": "abort-repeat",
            "ok": True,
            "payload": {"aborted": False, "aborted_run_ids": []},
        }

        # Wait longer than the LLM delay to verify ZERO late/partial chat events arrive!
        with contextlib.suppress(TimeoutError):
            extra = await asyncio.wait_for(ws.recv(), timeout=0.35)
            observed_events.append(json.loads(extra))

        verified.set()

    server, ws_url = await _start_mock_server(server_handler)
    try:
        llm = ScriptedCrewLLM(
            model="fake-crewai",
            delay_sec=0.25,
            responses=[{"speech": "这句绝不应该在取消后发出去。"}],
        )
        client = BcnV3Client(
            config=PlayerConfig(
                bcs_ws_url=ws_url,
                state_file=tmp_path / "id-abort.json",
                auto_onboard=False,
                heartbeat_interval_sec=30.0,
            ),
            player=CrewAIUndercoverPlayer(llm=llm),
        )
        stop = asyncio.Event()
        runner = asyncio.create_task(client.run_once(stop_event=stop))
        await asyncio.wait_for(verified.wait(), timeout=5.0)
        stop.set()
        await asyncio.wait_for(runner, timeout=5.0)

        assert observed_events == []
        assert client.metrics.final_events_sent == 0
        assert client.metrics.error_events_sent == 0
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_late_timed_out_task_and_stale_seq_are_dropped(tmp_path: Path) -> None:
    """Timed-out late tasks, stale outbound seq, and stale inbound seq are strictly dropped."""
    observed_events: list[dict[str, Any]] = []
    verified = asyncio.Event()

    async def server_handler(ws: Any) -> None:
        req = json.loads(await ws.recv())
        await ws.send(json.dumps(_v3_connect_ok(req["id"])))

        speech_prompt = wrap_state_machine_task(
            node_id="speak_2",
            display_name="2号发言",
            input_text="开局。",
            upstream_outputs=[],
            instruction=(
                "你是 2 号，你的词是【咖啡】。第 1 轮发言。"
                "输出一句话，不超过 25 字，描述你的词。"
            ),
        )
        # 1. Task with 40ms timeout vs 200ms LLM -> must time out & drop late completion
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "late-send",
                    "method": "chat.send",
                    "params": {
                        "session_key": "grp-1:late001",
                        "bcs_group_id": "grp-1",
                        "bcs_session_id": "grp-1:late001",
                        "seq": 5,
                        "timeout_ms": 40,
                        "message": {"role": "user", "content": speech_prompt},
                    },
                }
            )
        )
        ack = json.loads(await ws.recv())
        assert ack["ok"] is True

        # 2. Stale inbound seq=3 (< 5) on same session -> rejected without starting run
        await ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": "stale-inbound",
                    "method": "chat.send",
                    "params": {
                        "session_key": "grp-1:late001",
                        "bcs_group_id": "grp-1",
                        "bcs_session_id": "grp-1:late001",
                        "seq": 3,
                        "message": {"role": "user", "content": speech_prompt},
                    },
                }
            )
        )
        stale_res = json.loads(await ws.recv())
        assert stale_res["ok"] is False
        assert stale_res["error"]["code"] == "invalid_request"

        # Wait past LLM completion delay -> verify ZERO late final events arrive
        with contextlib.suppress(TimeoutError):
            extra = await asyncio.wait_for(ws.recv(), timeout=0.3)
            observed_events.append(json.loads(extra))

        verified.set()

    server, ws_url = await _start_mock_server(server_handler)
    try:
        llm = ScriptedCrewLLM(
            model="fake-crewai",
            delay_sec=0.2,
            responses=[{"speech": "迟到的发言绝不该发出。"}],
        )
        client = BcnV3Client(
            config=PlayerConfig(
                bcs_ws_url=ws_url,
                state_file=tmp_path / "id-late.json",
                auto_onboard=False,
                heartbeat_interval_sec=30.0,
            ),
            player=CrewAIUndercoverPlayer(llm=llm),
        )
        stop = asyncio.Event()
        runner = asyncio.create_task(client.run_once(stop_event=stop))
        await asyncio.wait_for(verified.wait(), timeout=5.0)

        # Direct stale outbound seq & stale epoch check on RunRegistry
        client.runs.register("run-seq-test", "grp-1:late001", connection_epoch=99)
        assert client.runs.try_commit_emit("run-seq-test", 99, seq=1, terminal=False) is True
        # Duplicate, expired, stale-epoch, and post-terminal seq must be dropped
        assert client.runs.try_commit_emit("run-seq-test", 99, seq=1, terminal=False) is False
        assert client.runs.try_commit_emit("run-seq-test", 99, seq=0, terminal=False) is False
        assert client.runs.try_commit_emit("run-seq-test", 98, seq=2, terminal=True) is False
        assert client.runs.try_commit_emit("run-seq-test", 99, seq=2, terminal=True) is True
        assert client.runs.try_commit_emit("run-seq-test", 99, seq=3, terminal=True) is False

        stop.set()
        await asyncio.wait_for(runner, timeout=5.0)

        assert observed_events == []
        assert client.metrics.final_events_sent == 0
        assert client.metrics.dropped_late_tasks >= 2
        assert client.metrics.dropped_stale_seq == 2
        assert client.metrics.dropped_stale_epoch == 1
        assert client.metrics.dropped_stale_inbound_seq == 1
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_bot_status_heartbeat_emitted_periodically(tmp_path: Path) -> None:
    """Client sends periodic bot.status heartbeats with idle status."""
    heartbeat_seen = asyncio.Event()
    received: list[dict[str, Any]] = []

    async def server_handler(ws: Any) -> None:
        req = json.loads(await ws.recv())
        await ws.send(json.dumps(_v3_connect_ok(req["id"])))
        hb = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
        received.append(hb)
        await ws.send(json.dumps({"type": "res", "id": hb["id"], "ok": True, "payload": {}}))
        heartbeat_seen.set()
        await asyncio.sleep(0.05)

    server, ws_url = await _start_mock_server(server_handler)
    try:
        client = BcnV3Client(
            config=PlayerConfig(
                bcs_ws_url=ws_url,
                state_file=tmp_path / "id-hb.json",
                auto_onboard=False,
                heartbeat_interval_sec=0.05,
            ),
            player=CrewAIUndercoverPlayer(llm=ScriptedCrewLLM(model="fake")),
        )
        stop = asyncio.Event()
        runner = asyncio.create_task(client.run_once(stop_event=stop))
        await asyncio.wait_for(heartbeat_seen.wait(), timeout=3.0)
        stop.set()
        await asyncio.wait_for(runner, timeout=3.0)

        assert len(received) == 1
        assert received[0]["method"] == "bot.status"
        assert received[0]["params"]["status"] == "idle"
        assert client.metrics.heartbeats_sent >= 1
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_identity_store_and_http_onboard_contract(tmp_path: Path) -> None:
    """Verify atomic identity persistence, URL mismatch guard, and POST /bots/onboard payload."""
    store = IdentityStore(tmp_path / ".state" / "identity.json")
    saved = BotIdentity(
        bot_uuid="bot-xyz",
        token="tok-xyz",
        name="CrewAI玩家小满",
        bcs_ws_url="ws://127.0.0.1:21000/ws/bot",
        onboarded=True,
    )
    store.save(saved)
    assert store.load(expected_ws_url="ws://127.0.0.1:21000/ws/bot") == saved
    assert store.load(expected_ws_url="ws://127.0.0.1:22000/ws/bot") is None

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        if request.method == "PUT":
            return httpx.Response(
                200,
                json={"success": True, "data": {"bot_uuid": "bot-xyz", "visibility": "public"}},
            )
        return httpx.Response(
            200,
            json={"bot_uuid": "bot-xyz", "onboarded": True, "name": "CrewAI玩家小满"},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        res = await onboard_bot(
            "http://127.0.0.1:21000/",
            "tok-xyz",
            default_onboard_profile("CrewAI玩家小满", "xiaoman"),
            client=http_client,
        )
        assert res["onboarded"] is True
        assert captured["method"] == "POST"
        assert captured["url"] == "http://127.0.0.1:21000/bots/onboard"
        assert captured["auth"] == "Bearer tok-xyz"
        assert captured["body"]["name"] == "CrewAI玩家小满"
        assert "undercover-game" in captured["body"]["domains"]
        assert "one-line-word-description" in captured["body"]["skills"]

        vis_res = await set_bot_visibility(
            "http://127.0.0.1:21000/",
            "bot-xyz",
            "tok-xyz",
            "public",
            client=http_client,
        )
        assert vis_res["success"] is True
        assert captured["method"] == "PUT"
        assert captured["url"] == "http://127.0.0.1:21000/bots/bot-xyz/visibility"
        assert captured["body"] == {"visibility": "public"}
