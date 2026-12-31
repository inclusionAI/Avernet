"""BCN transport tests with a real WebSocket peer and a loopback HTTP server."""

import asyncio
import json
import os
from dataclasses import replace
from uuid import uuid4

import pytest
from conftest import frame
from websockets.asyncio.server import serve

from dspy_player import transport
from dspy_player.engine import DSPyPlayer, create_lm
from dspy_player.identity import Identity, load, save
from dspy_player.transport import Connection, ProtocolError, negotiate, onboard


def welcome(request_id, identity):
    return {
        "type": "res",
        "id": request_id,
        "ok": True,
        "payload": {
            "bot_uuid": identity.bot_uuid,
            "token": identity.token,
            "protocol_version": 3,
            "env": {"UNTRUSTED_FIELD": "do not import"},
            "capabilities": {"canonical_session_id": True, "unified_run_events": True},
        },
    }


@pytest.mark.parametrize(
    "defect",
    [
        "wrong_id",
        "version",
        "capability",
        "token",
        "bot_uuid",
        "new",
        "unauthorized",
        "wrong_shape",
        "nonboolean",
    ],
)
def test_handshake_fails_closed(defect):
    saved = Identity("bot", uuid4().hex)
    response = welcome("hello", saved)
    data = response["payload"]
    match defect:
        case "wrong_id":
            response["id"] = "other"
        case "version":
            data["protocol_version"] = 2
        case "capability":
            data["capabilities"].pop("canonical_session_id")
        case "nonboolean":
            data["capabilities"]["unified_run_events"] = 1
        case "new":
            data["is_new"] = True
        case "unauthorized":
            response.update(ok=False, error={"code": "unauthorized", "message": saved.token})
        case "wrong_shape":
            data["capabilities"] = []
        case _:
            data[defect] = uuid4().hex
    with pytest.raises(ProtocolError) as error:
        negotiate(response, "hello", saved)
    assert saved.token not in str(error.value)


def test_identity_is_atomic_and_endpoint_bound(tmp_path, monkeypatch):
    path = tmp_path / "identity.json"
    saved = Identity("bot", uuid4().hex)
    host = "ws://localhost/ws/bot"
    assert load(path, host) is None
    save(path, host, saved)
    assert load(path, host) == saved
    assert saved.token not in repr(saved)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        load(path, host + "/elsewhere")

    def disk_error(*args):
        raise OSError

    monkeypatch.setattr(os, "replace", disk_error)
    with pytest.raises(OSError):
        save(path, host, Identity("other", uuid4().hex))
    assert load(path, host) == saved and list(tmp_path.iterdir()) == [path]
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        load(path, host)


async def test_real_onboarding(endpoint):
    settings, requests, _ = endpoint
    await onboard(settings, Identity("bot", settings.api_key))
    [(path, body, auth)] = requests
    assert auth and path == "/bots/onboard" and body["name"] == settings.name
    assert body["skills"] == [] and settings.api_key not in str(body)


async def test_end_to_end_reconnect_keeps_only_identity_and_receipts(endpoint, monkeypatch):
    cfg, model_requests, replies = endpoint
    replies.append("[[ ## answer ## ]]\n天气有变时常会带上。\n\n[[ ## completed ## ]]")
    observed = []
    identity = Identity("bot", uuid4().hex)

    async def peer(ws):
        hello = json.loads(await ws.recv())
        observed.append((ws.request.path, hello["method"], hello["params"]))
        await ws.send(json.dumps(welcome(hello["id"], identity)))
        await ws.send(json.dumps(frame()))
        observed.append(json.loads(await ws.recv()))
        if len(observed) == 2:
            observed.append(json.loads(await ws.recv()))
        else:
            text = "你在第 1 轮被投出局了。请说一句遗言，不超过 35 个字。"
            await ws.send(json.dumps(frame("new", text=text)))
            observed.append(json.loads(await ws.recv()))

    async def record_onboard(settings, who):
        assert who == identity
        await onboard(cfg, who)

    monkeypatch.setattr(transport, "onboard", record_onboard)
    monkeypatch.delenv("UNTRUSTED_FIELD", raising=False)
    async with asyncio.timeout(12), serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = replace(cfg, bcs_url=f"http://127.0.0.1:{port}")
        client = Connection(settings, DSPyPlayer(create_lm(settings)))
        await client.once()
        await client.once()
    start, ack, terminal, reconnect, ack2, rejected = observed
    assert start == (
        "/ws/bot",
        "bot.connect",
        {"protocol_version": 3, "client_kind": "dspy-undercover"},
    )
    assert reconnect[2]["token"] == identity.token
    assert ack == ack2 and ack["payload"]["run_id"] == "r1"
    assert (
        terminal["payload"]["state"] == "final"
        and terminal["payload"]["content"] == "天气有变时常会带上。"
    )
    assert not rejected["ok"] and rejected["error"]["code"] == "invalid_request"
    assert [r[0] for r in model_requests] == [
        "/bots/onboard",
        "/v1/chat/completions",
        "/bots/onboard",
    ]
    assert "UNTRUSTED_FIELD" not in os.environ
    assert set(json.loads(cfg.identity.read_text(encoding="utf-8"))) == {
        "endpoint",
        "bot_uuid",
        "token",
    }


async def test_already_connected_backoff_preserves_identity(endpoint, monkeypatch):
    settings, _, _ = endpoint
    saved = Identity("bot", uuid4().hex)
    save(settings.identity, settings.socket_url, saved)
    client = Connection(settings, DSPyPlayer(create_lm(settings)))
    waits = []

    async def reject():
        negotiate(
            {"id": "hello", "type": "res", "ok": False, "error": {"code": "already_connected"}},
            "hello",
            saved,
        )

    async def pause(delay):
        waits.append(delay)
        if len(waits) == 7:
            raise asyncio.CancelledError

    monkeypatch.setattr(client, "once", reject)
    monkeypatch.setattr(transport.asyncio, "sleep", pause)
    with pytest.raises(asyncio.CancelledError):
        await client.run()
    assert waits == [1, 2, 4, 8, 16, 30, 30]
    assert load(settings.identity, settings.socket_url) == saved


@pytest.mark.parametrize("scenario", ["ok", "rejected", "wrong_id"])
async def test_heartbeat_requires_matching_response(endpoint, monkeypatch, scenario):
    settings, _, _ = endpoint
    ticks = asyncio.Queue()
    inbound = asyncio.Queue()
    outbound = asyncio.Queue()

    async def clock(delay):
        assert delay == 60
        await ticks.get()

    async def incoming():
        while (item := await inbound.get()) is not None:
            yield json.dumps(item)

    monkeypatch.setattr(transport.asyncio, "sleep", clock)
    client = Connection(settings, DSPyPlayer(create_lm(settings)))
    async with asyncio.timeout(2):
        job = asyncio.create_task(client._serve(incoming(), outbound.put))
        ticks.put_nowait(True)
        ping = await outbound.get()
        assert ping["method"] == "bot.status" and ping["params"] == {}
        inbound.put_nowait(
            {
                "type": "res",
                "id": "other" if scenario == "wrong_id" else ping["id"],
                "ok": scenario != "rejected",
            }
        )
        if scenario == "ok":
            # A request is an ordered barrier after the heartbeat response.
            inbound.put_nowait(
                {
                    "type": "req",
                    "id": "sync",
                    "method": "chat.history",
                    "params": {"session_key": "g:1"},
                }
            )
            assert (await outbound.get())["id"] == "sync"
            ticks.put_nowait(True)
            assert (await outbound.get())["id"] != ping["id"]
            inbound.put_nowait(None)
            await job
        else:
            if scenario == "wrong_id":
                ticks.put_nowait(True)
            with pytest.raises(ConnectionError):
                await job
