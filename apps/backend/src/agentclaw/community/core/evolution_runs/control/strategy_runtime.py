"""Fence temporary Bot exchanges and persist immutable execution receipts."""

from __future__ import annotations

import asyncio
import json
import time
from abc import ABC, abstractmethod

from agentclaw.community.plugin_api.object_storage import (
    ImmutableObjectStorageCapability,
    ObjectCreateResult,
    ObjectReadStatus,
)

from ..protocols import RunJournal
from .strategy_bots import StrategyBotError, StrategyBotLease, validate_bot_workspace
from .strategy_resume import NoActiveStrategyRun
from .strategy_wakeup import inspect_session, run_prompt, wakeup_limit

PROMPT_SETTLEMENT_S = 90


class StrategyBotRuntime(StrategyBotLease, ABC):
    """Hosts supply workspace transfer and conversation transport."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.stopping = asyncio.Event()

        self._chats: set[asyncio.Task] = set()

    def _finished(self, task: asyncio.Task) -> None:
        self._chats.discard(task)
        if not task.cancelled():
            task.exception()  # The next relay reads the sanitized failure receipt.

    def stop(self) -> None:
        self.stopping.set()

    @abstractmethod
    async def _prepare(
        self,
        bot,
        run_id,
        slot,
        request,
        storage,
        *,
        prompt_mode=False,
        check_active=None,
    ): ...

    @abstractmethod
    async def _chat(self, row, journal, bot, session, prompt, timeout): ...

    # Hosts that support verified session reads provide an async context manager.
    _session_rpc = None

    async def _exchange_prompt(self, row, journal, bot, session, prompt, timeout):
        api = row["payload"]["spec"].get("api") or {}
        request = api.get("request")
        if self._session_rpc is None or row["scope"] != self.repo_scope or not request:
            return await self._chat(row, journal, bot, session, prompt, timeout)
        budget = request.get("budget", {})
        # Runs frozen before wakeups were introduced retain single-send behavior.
        if not budget.get("max_strategy_wakeups"):
            return await self._chat(row, journal, bot, session, prompt, timeout)
        limit = wakeup_limit(budget)
        deadline = asyncio.get_running_loop().time() + timeout

        async def send(message, attempt):
            await self._validate_binding(row, journal, bot)
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise StrategyBotError("strategy_deadline")
            try:
                return await self._chat(row, journal, bot, session, message, remaining)
            except NoActiveStrategyRun:
                if attempt >= limit:
                    raise
                return ""

        async def probe(since_ms):
            await self._validate_binding(row, journal, bot)
            async with self._session_rpc(bot) as rpc:
                return await inspect_session(rpc, session, since_ms)

        async with asyncio.timeout(timeout):
            result = await run_prompt(send, probe, prompt, limit, deadline=deadline)
            await self._validate_binding(row, journal, bot)
            if not isinstance(result, str) or not 0 < len(result.encode()) <= 96000:
                raise StrategyBotError("invalid_result")
            return result

    async def _active(self, row, journal):
        current = await asyncio.to_thread(journal.get, row["scope"], row["id"])
        if (
            self.stopping.is_set()
            or not current
            or current["state"] != "running"
            or current.get("fence") != row.get("fence")
            or current["payload"]["mount_state"]["phase"] != "strategy_running"
            or time.time() >= current["payload"]["mount_state"]["deadline_ts"]
        ):
            raise StrategyBotError("strategy_cancelled")

    async def _validate_binding(self, row, journal, bot):
        await self._active(row, journal)
        owner, source, _, child = self._identity(row)
        if (row["payload"]["spec"].get("api") or {}).get("owner_source"):
            await asyncio.to_thread(self._check_source, row, source, owner)
        live = await asyncio.to_thread(self._child, owner, source, child)
        if not live or any(
            live[k] != bot[k] for k in ("device_id", "binding_id", "active_engine")
        ):
            raise StrategyBotError("strategy_binding_mismatch")

    async def run_slot(
        self, row: dict, journal: RunJournal, slot: int, digest: str, request: dict
    ) -> str | None:
        """One initial send per slot. Only its owner may wake a verified idle session."""
        await self._active(row, journal)
        bot = await asyncio.to_thread(self.acquire, row)
        if bot is None:
            return None
        storage = self.storage.get()
        if not isinstance(storage, ImmutableObjectStorageCapability):
            raise StrategyBotError("strategy_lease_unavailable")
        # These receipts sit outside the sandbox-writable output directory. An
        # interrupted WS call has no recoverable OpenAPI handle: never resend it.
        key = f"rsi/runs/{row['id']}/strategy-chat/{slot}"
        saved = await asyncio.to_thread(storage.read_object, key + ".result")
        if saved.status == ObjectReadStatus.FAILED:
            raise StrategyBotError("strategy_receipt_unavailable")
        if saved.status == ObjectReadStatus.FOUND:
            result = json.loads(saved.content)
            if result["digest"] != digest or result["bot"] != bot["bot_id"]:
                raise StrategyBotError("strategy_receipt_mismatch")
            if result.get("error") in (
                "strategy_workspace_mismatch",
                "strategy_workspace_transfer_failed",
            ):
                raise StrategyBotError(result["error"])
            if result.get("error"):
                raise StrategyBotError("strategy_delivery_uncertain")
            return result["content"]
        started = await asyncio.to_thread(storage.read_object, key + ".started")
        if started.status == ObjectReadStatus.FOUND:
            marker = json.loads(started.content)
            if marker["digest"] == digest and time.time() < marker["until"]:
                return None  # A different worker may still be streaming the reply.
            raise StrategyBotError("strategy_delivery_uncertain")
        if started.status != ObjectReadStatus.NOT_FOUND:
            raise StrategyBotError("strategy_receipt_unavailable")
        prompt_mode = row["scope"] == self.repo_scope
        if row["scope"] == self.bot_scope and "workspace_v1" in request:
            validate_bot_workspace(row["payload"]["spec"], request)
            prompt_mode = True
        api = row["payload"]["spec"].get("api")
        if api:
            request = request | {"snapshot_files": api["manifest"]}
        _, _, _, child = self._identity(row)

        async def prepare():
            prepared = await self._prepare(
                bot,
                row["id"],
                slot,
                request,
                storage,
                prompt_mode=prompt_mode,
                check_active=lambda: self._active(row, journal),
            )
            await self._validate_binding(row, journal, bot)
            return prepared

        # Claim before a long transfer. A second poll must never rewrite an active Bot's files.
        prepared = None if "workspace_v1" in request else await prepare()
        remaining = row["payload"]["mount_state"]["deadline_ts"] - time.time()
        timeout = (
            remaining - PROMPT_SETTLEMENT_S if prompt_mode else min(600, remaining - 10)
        )
        if timeout <= 0:
            raise StrategyBotError("strategy_deadline")
        until = (
            row["payload"]["mount_state"]["deadline_ts"]
            if prepared is None
            else time.time() + timeout + 5
        )
        marker = json.dumps({"digest": digest, "bot": child, "until": until}).encode()
        claim = await asyncio.to_thread(
            storage.create_object_if_absent, key + ".started", marker
        )
        if claim == ObjectCreateResult.ALREADY_EXISTS:
            return None
        if claim != ObjectCreateResult.CREATED:
            raise StrategyBotError("strategy_delivery_uncertain")

        async def exchange():
            # A long chat outlives the short poll lease. It can only publish a
            # write-once receipt. Only the lease owner advances the relay cursor.
            receipt = {"digest": digest, "bot": child}
            try:
                await self._active(row, journal)
                if prepared is None:
                    async with asyncio.timeout(timeout):
                        session, prompt = await prepare()
                    chat_timeout = min(
                        timeout, until - time.time() - PROMPT_SETTLEMENT_S
                    )
                    if chat_timeout <= 0:
                        raise StrategyBotError("strategy_deadline")
                else:
                    session, prompt = prepared
                    chat_timeout = timeout
                content = await self._exchange_prompt(
                    row, journal, bot, session, prompt, chat_timeout
                )
                receipt["content"] = content
            except StrategyBotError as exc:
                if str(exc) == "strategy_cancelled":
                    raise
                receipt["error"] = (
                    str(exc)
                    if str(exc)
                    in (
                        "strategy_workspace_mismatch",
                        "strategy_workspace_transfer_failed",
                    )
                    else "strategy_execution_failed"
                )
                raise
            except Exception:
                receipt["error"] = "strategy_execution_failed"
                raise
            finally:
                if "content" in receipt or "error" in receipt:
                    saved = await asyncio.to_thread(
                        storage.create_object_if_absent,
                        key + ".result",
                        json.dumps(receipt, ensure_ascii=False).encode(),
                    )
                    if saved != ObjectCreateResult.CREATED:
                        raise StrategyBotError("strategy_receipt_unavailable")
            return content

        chat = asyncio.create_task(exchange())
        self._chats.add(chat)
        chat.add_done_callback(self._finished)
        done, _ = await asyncio.wait({chat}, timeout=1)
        return chat.result() if done else None
