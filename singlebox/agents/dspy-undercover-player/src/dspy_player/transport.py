"""BCN V3 handshake, onboarding, heartbeat and reconnect policy."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from uuid import uuid4

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from .config import Settings
from .domain import Player
from .identity import Identity, load, save
from .runtime import Receipts, Runtime, Send

log = logging.getLogger(__name__)


class ProtocolError(RuntimeError):
    """Only constant, safe-to-log messages belong here."""


def _request(method: str, **params) -> dict:
    return {"type": "req", "id": uuid4().hex, "method": method, "params": params}


def _frame(raw: str | bytes) -> dict:
    if isinstance(raw, str):
        frame = json.loads(raw)
        if isinstance(frame, dict):
            return frame
    raise ProtocolError("Expected a JSON text frame")


def negotiate(reply: dict, request_id: str, saved: Identity | None) -> Identity:
    if reply.get("type") != "res" or reply.get("id") != request_id:
        raise ProtocolError("Unexpected bot.connect response")
    if reply.get("ok") is not True:
        error = reply.get("error")
        if isinstance(error, dict) and error.get("code") in {"already_connected", "unavailable"}:
            raise ConnectionError("BCN temporarily unavailable")
        raise ProtocolError("BCN rejected bot.connect. Check the saved identity and protocol")
    data = reply.get("payload")
    caps = data.get("capabilities") if isinstance(data, dict) else None
    if (
        not isinstance(caps, dict)
        or data.get("protocol_version") != 3
        or caps.get("canonical_session_id") is not True
        or caps.get("unified_run_events") is not True
    ):
        raise ProtocolError("BCN V3 canonical sessions and unified run events required")
    identity = Identity(data.get("bot_uuid"), data.get("token"))
    if saved and (saved != identity or data.get("is_new") is True):
        raise ProtocolError("BCN returned a different identity. Check the saved state")
    if data.get("deprecation"):
        log.warning("BCN reports protocol deprecation")
    return identity


async def onboard(settings: Settings, identity: Identity) -> None:
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            settings.bcs_url + "/bots/onboard",
            headers={"Authorization": f"Bearer {identity.token}"},
            json={
                "name": settings.name,
                "summary": "DSPy 谁是卧底玩家",
                "skills": [],
                "domains": [],
                "scopes": [],
            },
        )
    if response.status_code >= 500 or response.status_code == 429:
        raise ConnectionError("BCN onboarding temporarily unavailable")
    if not response.is_success or response.json().get("onboarded") is not True:
        raise ProtocolError("BCN onboarding failed. Check the bot name and permissions")


class Connection:
    def __init__(self, settings: Settings, player: Player):
        self.settings = settings
        self.player = player
        self.receipts: Receipts = OrderedDict()
        self.delay = 1

    async def once(self) -> None:
        cfg = self.settings
        try:
            saved = load(cfg.identity, cfg.socket_url)
        except (OSError, ValueError, KeyError) as exc:
            raise ProtocolError("Could not read the identity for this BCN endpoint") from exc
        async with connect(cfg.socket_url, proxy=None, open_timeout=15, close_timeout=3) as ws:
            write_lock = asyncio.Lock()

            async def send(frame: dict) -> None:
                async with write_lock, asyncio.timeout(15):
                    await ws.send(json.dumps(frame, ensure_ascii=False))

            hello = _request("bot.connect", protocol_version=3, client_kind="dspy-undercover")
            if saved:
                hello["params"]["token"] = saved.token
            await send(hello)
            async with asyncio.timeout(15):
                identity = negotiate(_frame(await ws.recv()), hello["id"], saved)
            if not saved:
                try:
                    save(cfg.identity, cfg.socket_url, identity)
                except OSError as exc:
                    raise ProtocolError("Could not persist BCN identity") from exc
            await onboard(cfg, identity)
            self.delay = 1
            log.info("DSPy player connected, BCN V3 ready")
            await self._serve(ws, send)

    async def _serve(self, ws: ClientConnection, send: Send) -> None:
        runtime = Runtime(self.player, send, receipts=self.receipts)
        pending_status: str | None = None

        async def heartbeat() -> None:
            nonlocal pending_status
            while True:
                await asyncio.sleep(60)
                if pending_status:
                    raise ConnectionError("Missing heartbeat ACK")
                request = _request("bot.status")
                pending_status = request["id"]
                await send(request)

        async def receive() -> None:
            nonlocal pending_status
            async for raw in ws:
                frame = _frame(raw)
                if (
                    frame.get("type") == "res"
                    and pending_status
                    and frame.get("id") == pending_status
                ):
                    if frame.get("ok") is not True:
                        raise ConnectionError("Rejected heartbeat")
                    pending_status = None
                else:
                    await runtime.dispatch(frame)

        jobs = [
            asyncio.create_task(coro) for coro in (receive(), heartbeat(), runtime.failed.wait())
        ]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
            if runtime.failed.is_set():
                raise ConnectionError("BCN terminal write failed")
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await runtime.close()

    async def run(self) -> None:
        while True:
            try:
                await self.once()
            except (OSError, ConnectionClosed, httpx.TransportError):
                pass
            log.warning("BCN disconnected, retrying in %d seconds", self.delay)
            await asyncio.sleep(self.delay)
            self.delay = min(30, self.delay * 2)
