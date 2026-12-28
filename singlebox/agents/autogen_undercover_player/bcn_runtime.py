#!/usr/bin/env python3
"""
BCN V3 WebSocket Runtime Adapter for the AutoGen Undercover Player.

Implements the full Bot Coordination Network (BCN) V3 protocol specified in
`docs/bot-integration.zh-CN.md`:
  - `bot.connect` handshake (`protocol_version=3`, verifies `unified_run_events` &
    `canonical_session_id`, persists/reuses token, applies `env` variables)
  - Periodic `bot.status` heartbeat
  - `chat.send` immediate ACK with unique `run_id` + canonical V3 `chat` Run Event (`final`/`error`)
  - `chat.inject` silent observation ACK (records into per-session history, never replies)
  - `chat.abort` exact `(session_key, run_id)` task cancellation + late-frame suppression
  - `chat.history` canonical per-`session_key` history retrieval
  - Exponential backoff reconnect with `already_connected` backoff handling
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

import httpx
import websockets

logger = logging.getLogger("autogen_undercover.bcn")

MessageHandler = Callable[[str, str, dict[str, Any]], Awaitable[str]]
OnboardCallback = Callable[[str, str, str, str], Awaitable[None]]


async def default_onboard_bot(bcs_api_url: str, token: str, bot_name: str, bot_summary: str) -> None:
    """Register bot metadata on BCS via POST /bots/onboard and set visibility=public (idempotent)."""
    base = bcs_api_url.rstrip("/")
    url = base + "/bots/onboard"
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, trust_env=False) as client:
        resp = await client.post(
            url,
            headers=headers,
            json={
                "name": bot_name,
                "summary": bot_summary,
                "skills": [],
                "domains": [],
                "scopes": [],
            },
        )
        if not resp.is_success:
            raise RuntimeError(f"BCN onboarding failed with HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        if data.get("onboarded") is not True:
            raise RuntimeError(f"BCN onboarding did not complete: {data}")
        bot_uuid = data.get("bot_uuid")
        if bot_uuid:
            vis_resp = await client.put(
                f"{base}/bots/{bot_uuid}/visibility",
                headers=headers,
                json={"visibility": "public"},
            )
            if not vis_resp.is_success:
                logger.warning(
                    "Setting visibility=public for %s returned HTTP %s: %s",
                    bot_uuid,
                    vis_resp.status_code,
                    vis_resp.text[:160],
                )
    logger.info("Onboarded AutoGen bot %r at %s", bot_name, url)


def extract_text_content(message: dict[str, Any]) -> str:
    """Normalize BCN `message.content` (list of blocks or plain string) into text."""
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return str(content)


@dataclass
class RunRecord:
    run_id: str
    session_key: str
    task: asyncio.Task[None] | None = None
    state: str = "running"  # running | final | aborted | error
    seq: int = 0


@dataclass
class BcnV3Runtime:
    bcn_url: str = "ws://127.0.0.1:21000/ws/bot"
    handler: MessageHandler = None  # type: ignore[assignment]
    bcs_api_url: str | None = "http://127.0.0.1:21000"
    bot_name: str = "AutoGen 玩家"
    bot_summary: str = "Microsoft AutoGen (autogen-agentchat) 谁是卧底玩家"
    onboard_fn: OnboardCallback | None = default_onboard_bot
    client_kind: str = "autogen-agentchat"
    token_file: Path | None = None
    heartbeat_interval_s: float = 60.0
    initial_backoff_s: float = 1.0
    max_backoff_s: float = 30.0

    token: str | None = None
    bot_uuid: str | None = None
    _runs: dict[str, RunRecord] = field(default_factory=dict)
    _aborted_run_ids: set[str] = field(default_factory=set)
    _history: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    _ws: Any = None

    def __post_init__(self) -> None:
        if self.token is None and self.token_file and self.token_file.exists():
            saved = self.token_file.read_text(encoding="utf-8").strip()
            if saved:
                self.token = saved

    def _save_token(self, token: str) -> None:
        self.token = token
        if self.token_file:
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(self.token_file, flags, 0o600)
            try:
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
                fh = os.fdopen(fd, "w", encoding="utf-8")
            except BaseException:
                os.close(fd)
                raise
            with fh:
                fh.write(token + "\n")

    async def _send_json(self, ws: Any, payload: dict[str, Any]) -> None:
        async with self._send_lock:
            await ws.send(json.dumps(payload, ensure_ascii=False))

    async def _send_error(
        self, ws: Any, req_id: str, code: str, message: str, retryable: bool = False
    ) -> None:
        await self._send_json(
            ws,
            {
                "type": "res",
                "id": req_id,
                "ok": False,
                "error": {
                    "code": code,
                    "message": message,
                    "retryable": retryable,
                    "retry_after_ms": None,
                },
            },
        )

    def _append_history(self, session_key: str, role: str, content: str, ts_ms: int | None = None) -> None:
        self._history.setdefault(session_key, []).append(
            {
                "role": role,
                "content": content,
                "timestamp": ts_ms if ts_ms is not None else int(time.time() * 1000),
            }
        )

    async def handshake(self, ws: Any) -> dict[str, Any]:
        req_id = f"connect-{uuid4().hex[:8]}"
        params: dict[str, Any] = {
            "protocol_version": 3,
            "client_kind": self.client_kind,
        }
        if self.token:
            params["token"] = self.token

        await self._send_json(
            ws,
            {
                "type": "req",
                "id": req_id,
                "method": "bot.connect",
                "params": params,
            },
        )
        raw = await ws.recv()
        res = json.loads(raw)
        if not res.get("ok"):
            err = res.get("error") or {}
            raise RuntimeError(f"bot.connect failed ({err.get('code', 'unknown')}): {err.get('message', '')}")

        payload = res["payload"]
        if payload.get("protocol_version") != 3:
            raise RuntimeError(f"Expected BCN protocol_version=3, got {payload.get('protocol_version')}")
        caps = payload.get("capabilities") or {}
        if not (caps.get("unified_run_events") and caps.get("canonical_session_id")):
            raise RuntimeError(f"Missing required V3 capabilities: {caps}")

        if payload.get("token"):
            self._save_token(payload["token"])
        self.bot_uuid = payload.get("bot_uuid")
        for k, v in (payload.get("env") or {}).items():
            os.environ[str(k)] = str(v)

        logger.info("Connected to BCN V3: bot_uuid=%s is_new=%s", self.bot_uuid, payload.get("is_new"))
        return payload

    async def _heartbeat_loop(self, ws: Any) -> None:
        seq = 0
        while not self._stop_event.is_set():
            await asyncio.sleep(self.heartbeat_interval_s)
            seq += 1
            try:
                await self._send_json(
                    ws,
                    {
                        "type": "req",
                        "id": f"status-{seq}-{uuid4().hex[:6]}",
                        "method": "bot.status",
                        "params": {},
                    },
                )
            except Exception:
                return

    async def _emit_chat_event(
        self,
        ws: Any,
        record: RunRecord,
        state: str,
        content: str | None = None,
        error_msg: str | None = None,
    ) -> bool:
        """Emit canonical V3 `chat` Run Event unless the run was aborted."""
        if record.run_id in self._aborted_run_ids or record.state == "aborted":
            logger.info("Suppressed late %s event for aborted run_id=%s", state, record.run_id)
            return False

        record.seq += 1
        payload: dict[str, Any] = {
            "runId": record.run_id,
            "sessionId": record.session_key,
            "seq": record.seq,
            "ts": int(time.time() * 1000),
            "state": state,
        }
        if content is not None:
            payload["content"] = content
        if state == "final":
            payload["stopReason"] = "complete"
        if error_msg is not None:
            payload["error"] = error_msg

        await self._send_json(
            ws,
            {
                "type": "event",
                "event": "chat",
                "payload": payload,
                "seq": record.seq,
            },
        )
        return True

    async def _execute_chat_send(
        self,
        ws: Any,
        record: RunRecord,
        prompt_text: str,
        params: dict[str, Any],
    ) -> None:
        timeout_ms = params.get("timeout_ms")
        timeout_s = (float(timeout_ms) / 1000.0) if timeout_ms else None
        try:
            coro = self.handler(record.session_key, prompt_text, params)
            reply = await (asyncio.wait_for(coro, timeout=timeout_s) if timeout_s else coro)
            if record.run_id in self._aborted_run_ids or record.state == "aborted":
                logger.info("Discarding late completion for aborted run_id=%s", record.run_id)
                return
            record.state = "final"
            emitted = await self._emit_chat_event(ws, record, state="final", content=reply)
            if emitted:
                self._append_history(record.session_key, "assistant", reply)
        except asyncio.CancelledError:
            record.state = "aborted"
            self._aborted_run_ids.add(record.run_id)
            logger.info("Cancelled active task for run_id=%s", record.run_id)
        except asyncio.TimeoutError:
            if record.run_id in self._aborted_run_ids or record.state == "aborted":
                return
            record.state = "error"
            await self._emit_chat_event(ws, record, state="error", error_msg="handler timeout")
        except Exception as exc:
            if record.run_id in self._aborted_run_ids or record.state == "aborted":
                return
            record.state = "error"
            logger.exception("Handler error for run_id=%s", record.run_id)
            await self._emit_chat_event(ws, record, state="error", error_msg=str(exc))

    def _validate_v3_session(self, params: dict[str, Any]) -> tuple[str | None, str | None]:
        session_id = params.get("bcs_session_id")
        session_key = params.get("session_key")
        if not isinstance(session_id, str) or not session_id.strip():
            return None, "V3 request missing non-empty bcs_session_id"
        if isinstance(session_key, str) and session_key.strip() and session_key != session_id:
            return None, f"V3 session_key ({session_key}) must match bcs_session_id ({session_id})"
        return session_id, None

    async def handle_frame(self, ws: Any, frame: dict[str, Any]) -> None:
        ftype = frame.get("type")
        if ftype == "res":
            # Response to client-initiated requests like bot.status
            return
        if ftype != "req":
            return

        req_id = str(frame.get("id", ""))
        method = frame.get("method", "")
        params = frame.get("params") or {}

        if method == "chat.send":
            session_key, err = self._validate_v3_session(params)
            if err or session_key is None:
                await self._send_error(ws, req_id, "invalid_request", err or "invalid session")
                return
            if not req_id.strip():
                await self._send_error(ws, req_id, "invalid_request", "chat.send requires non-empty frame id")
                return

            # Retain BCS's delivery request ID as run_id so ACK, V3 final events, and
            # exact-run chat.abort correlate on the same BCS state-machine scope.
            existing = self._runs.get(req_id)
            if existing is not None:
                if existing.session_key != session_key:
                    await self._send_error(
                        ws,
                        req_id,
                        "invalid_request",
                        f"Delivery id {req_id!r} already bound to another session",
                    )
                    return
                await self._send_json(
                    ws,
                    {
                        "type": "res",
                        "id": req_id,
                        "ok": True,
                        "payload": {"run_id": req_id},
                    },
                )
                return

            msg = params.get("message") or {}
            prompt_text = extract_text_content(msg)
            self._append_history(session_key, msg.get("role", "user"), prompt_text, msg.get("timestamp"))

            run_id = req_id
            record = RunRecord(run_id=run_id, session_key=session_key)
            self._runs[run_id] = record

            await self._send_json(
                ws,
                {
                    "type": "res",
                    "id": req_id,
                    "ok": True,
                    "payload": {"run_id": run_id},
                },
            )
            record.task = asyncio.create_task(self._execute_chat_send(ws, record, prompt_text, params))

        elif method == "chat.inject":
            session_key, err = self._validate_v3_session(params)
            if err or session_key is None:
                await self._send_error(ws, req_id, "invalid_request", err or "invalid session")
                return
            msg = params.get("message") or {}
            text = extract_text_content(msg)
            self._append_history(session_key, msg.get("role", "user"), text, msg.get("timestamp"))
            await self._send_json(ws, {"type": "res", "id": req_id, "ok": True, "payload": {}})

        elif method == "chat.abort":
            session_key = params.get("session_key")
            run_id = params.get("run_id")
            if not isinstance(session_key, str) or not isinstance(run_id, str):
                await self._send_error(ws, req_id, "invalid_request", "chat.abort requires session_key and run_id")
                return

            record = self._runs.get(run_id)
            if record is None or record.session_key != session_key:
                await self._send_error(
                    ws,
                    req_id,
                    "not_found",
                    f"Unknown run_id={run_id} for session_key={session_key}",
                )
                return

            if record.state in ("final", "aborted", "error"):
                # Idempotent success for terminal runs: empty aborted_run_ids per spec §5.3
                await self._send_json(
                    ws,
                    {
                        "type": "res",
                        "id": req_id,
                        "ok": True,
                        "payload": {"aborted": True, "aborted_run_ids": []},
                    },
                )
                return

            record.state = "aborted"
            self._aborted_run_ids.add(run_id)
            if record.task and not record.task.done():
                record.task.cancel()
                try:
                    await record.task
                except asyncio.CancelledError:
                    pass

            await self._send_json(
                ws,
                {
                    "type": "res",
                    "id": req_id,
                    "ok": True,
                    "payload": {"aborted": True, "aborted_run_ids": [run_id]},
                },
            )

        elif method == "chat.history":
            session_key = params.get("session_key")
            if not isinstance(session_key, str) or not session_key.strip():
                await self._send_error(ws, req_id, "invalid_request", "chat.history requires session_key")
                return
            limit = int(params.get("limit", 50))
            msgs = self._history.get(session_key, [])[-limit:] if limit > 0 else []
            session_id = session_key.split(":", 1)[0]
            await self._send_json(
                ws,
                {
                    "type": "res",
                    "id": req_id,
                    "ok": True,
                    "payload": {
                        "session_key": session_key,
                        "session_id": session_id,
                        "messages": msgs,
                    },
                },
            )

        else:
            await self._send_error(ws, req_id, "unknown_method", f"Unsupported method: {method}")

    async def run_once(self) -> None:
        async with websockets.connect(self.bcn_url, proxy=None, max_size=1_048_576) as ws:
            self._ws = ws
            payload = await self.handshake(ws)
            fresh_token = payload.get("token") or self.token
            if self.onboard_fn and self.bcs_api_url and fresh_token:
                await self.onboard_fn(self.bcs_api_url, fresh_token, self.bot_name, self.bot_summary)
            hb_task = asyncio.create_task(self._heartbeat_loop(ws))
            try:
                async for raw in ws:
                    if self._stop_event.is_set():
                        break
                    frame = json.loads(raw)
                    await self.handle_frame(ws, frame)
            finally:
                hb_task.cancel()
                self._ws = None
                for rec in list(self._runs.values()):
                    if rec.task and not rec.task.done():
                        rec.state = "aborted"
                        self._aborted_run_ids.add(rec.run_id)
                        rec.task.cancel()

    async def run_forever(self) -> None:
        backoff = self.initial_backoff_s
        while not self._stop_event.is_set():
            try:
                await self.run_once()
                backoff = self.initial_backoff_s
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                logger.warning("BCN connection dropped (%s); reconnecting in %.1fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(self.max_backoff_s, backoff * 2.0)

    def stop(self) -> None:
        self._stop_event.set()
