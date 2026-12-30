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

from ..protocols import RunConflict, RunJournal
from ..recovery import RunLease
from .strategy_bots import StrategyBotError, StrategyBotLease, validate_bot_workspace
from .strategy_resume import NoActiveStrategyRun
from .strategy_wakeup import inspect_session, run_prompt, wakeup_limit

PROMPT_SETTLEMENT_S = 90
RESULT_GRACE_S = 5


def _owns(row, current, polling=False):
    lease = row["payload"].get("execution_lease")
    if not lease or polling:
        return current.get("fence") == row.get("fence")
    live = current["payload"].get("execution_lease") or {}
    return live.get("owner") == lease["owner"] and live["until"] > time.time()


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

    async def shutdown(self) -> None:
        """Detach local streams and let each slot release its execution lease."""
        self.stop()
        chats = list(self._chats)
        for chat in chats:
            chat.cancel()
        await asyncio.gather(*chats, return_exceptions=True)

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
    _resume_chat = None

    async def _exchange_prompt(
        self, row, journal, bot, session, prompt, timeout, *, wake_key=None
    ):
        api = row["payload"]["spec"].get("api") or {}
        request = api.get("request")
        workspace = row["scope"] == self.bot_scope and wake_key is not None
        if (
            self._session_rpc is None
            or (row["scope"] != self.repo_scope and not workspace)
            or not request
        ):
            return await self._chat(row, journal, bot, session, prompt, timeout)
        budget = (
            (api.get("bot_policy") or {}).get("budget", {})
            if workspace
            else request.get("budget", {})
        )
        idle = budget.get("strategy_idle_timeout_s")
        # Runs frozen before wakeups were introduced retain single-send behavior.
        if not budget.get("max_strategy_wakeups"):
            return await self._chat(row, journal, bot, session, prompt, timeout)
        limit = wakeup_limit(budget)
        deadline = asyncio.get_running_loop().time() + timeout

        async def send(message, attempt):
            await self._validate_binding(row, journal, bot)
            if workspace and attempt:
                # Create once before sending. Reattachment only observes the session.
                result = await asyncio.to_thread(
                    self.storage.get().create_object_if_absent,
                    f"{wake_key}.wake-{attempt}",
                    json.dumps({"session": session, "at": time.time()}).encode(),
                )
                if result != ObjectCreateResult.CREATED:
                    raise StrategyBotError("strategy_receipt_unavailable")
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
                return await inspect_session(
                    rpc, session, since_ms, idle=idle, bot=workspace
                )

        async with asyncio.timeout(timeout):
            result = await run_prompt(
                send, probe, prompt, limit, deadline=deadline, idle=idle, bot=workspace
            )
            await self._validate_binding(row, journal, bot)
            if not isinstance(result, str) or not 0 < len(result.encode()) <= 96000:
                raise StrategyBotError("invalid_result")
            return result

    async def _active(self, row, journal, *, polling=False):
        current = await asyncio.to_thread(journal.get, row["scope"], row["id"])
        if (
            self.stopping.is_set()
            or not current
            or current["state"] != "running"
            or not _owns(row, current, polling)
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
        await self._active(row, journal, polling=True)
        bot = await asyncio.to_thread(self.acquire, row)
        if bot is None:
            return None
        storage = self.storage.get()
        if not isinstance(storage, ImmutableObjectStorageCapability):
            raise StrategyBotError("strategy_lease_unavailable")
        # These receipts sit outside the sandbox-writable output directory. An
        # interrupted WS call may be reattached, never resent.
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
        recoverable = self._resume_chat is not None and "deadline" in row
        prior = None
        if started.status == ObjectReadStatus.FOUND:
            prior = json.loads(started.content)
            if (
                prior["digest"] != digest
                or prior.get("bot", bot["bot_id"]) != bot["bot_id"]
            ):
                raise StrategyBotError("strategy_delivery_uncertain")
            # The work deadline does not invalidate a reply still being
            # committed by the lease owner. Never start more work in this gap.
            live = row["payload"].get("execution_lease") or {}
            now = time.time()
            if live.get("stage") == f"strategy/{slot}" and live.get("until", 0) > now:
                return None
            if not recoverable or not prior.get("reattach"):
                if now >= prior["until"] + RESULT_GRACE_S:
                    raise StrategyBotError("strategy_delivery_uncertain")
                return None
        elif started.status != ObjectReadStatus.NOT_FOUND:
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
        prepared = None if recoverable or "workspace_v1" in request else await prepare()
        # Freeze one absolute work deadline, including preparation. Reconnecting
        # must neither grant a fresh slot nor consume the settlement reserve.
        now = time.time()
        reserve = PROMPT_SETTLEMENT_S if prompt_mode else 10
        until = row["payload"]["mount_state"]["deadline_ts"] - reserve
        if not prompt_mode:
            until = min(until, now + 600)
        if prior is not None:
            until = min(until, prior["until"])

        def remaining():
            seconds = until - time.time()
            if seconds <= 0:
                raise StrategyBotError("strategy_deadline")
            return seconds

        remaining()
        lease = None
        if recoverable:
            lease = await RunLease.claim(journal, row, f"strategy/{slot}")
            if lease is None:
                return None
            row = lease.row
        if prior is None:
            marker = json.dumps(
                dict(digest=digest, bot=child, until=until, reattach=recoverable)
            ).encode()
            claim = await asyncio.to_thread(
                storage.create_object_if_absent, key + ".started", marker
            )
            if claim != ObjectCreateResult.CREATED:
                if lease:
                    await lease.relinquish()
                if claim == ObjectCreateResult.ALREADY_EXISTS:
                    return None
                raise StrategyBotError("strategy_delivery_uncertain")

        async def invoke():
            nonlocal until
            await self._validate_binding(row, journal, bot)
            if lease:
                sent = await asyncio.to_thread(storage.read_object, key + ".sent")
                if sent.status == ObjectReadStatus.FOUND:
                    proof = json.loads(sent.content)
                    if (
                        proof["digest"] != digest
                        or proof["bot"] != child
                        or proof["binding"] != bot["binding_id"]
                        or proof["device"] != bot["device_id"]
                        or proof["engine"] != bot["active_engine"]
                    ):
                        raise StrategyBotError("strategy_binding_mismatch")
                    if not prompt_mode:
                        # Older markers only carried the stage deadline.
                        until = min(until, proof["sent_at_ms"] / 1000 + 600)
                    async with asyncio.timeout(remaining()):
                        return await self._resume_chat(row, journal, bot, proof)
                if sent.status != ObjectReadStatus.NOT_FOUND:
                    raise StrategyBotError("strategy_receipt_unavailable")
            if prepared is None:
                async with asyncio.timeout(remaining()):
                    session, prompt = await prepare()
            else:
                session, prompt = prepared
            if lease:
                await lease.check()
                proof = dict(
                    digest=digest,
                    bot=child,
                    session=session,
                    binding=bot["binding_id"],
                    device=bot["device_id"],
                    engine=bot["active_engine"],
                    sent_at_ms=int(time.time() * 1000),
                )
                saved = await asyncio.to_thread(
                    storage.create_object_if_absent,
                    key + ".sent",
                    json.dumps(proof).encode(),
                )
                if saved != ObjectCreateResult.CREATED:
                    raise StrategyBotError("strategy_receipt_unavailable")
            timeout = remaining()
            async with asyncio.timeout(timeout):
                return await self._exchange_prompt(
                    row,
                    journal,
                    bot,
                    session,
                    prompt,
                    timeout,
                    wake_key=key if row["scope"] == self.bot_scope else None,
                )

        async def exchange():
            # A long chat outlives the short poll lease. It can only publish a
            # write-once receipt. Only the lease owner advances the relay cursor.
            receipt = {"digest": digest, "bot": child}
            try:
                content = await invoke()
                if lease:
                    await self._validate_binding(row, journal, bot)
                receipt["content"] = content
            except StrategyBotError as exc:
                if str(exc) in ("strategy_cancelled", "strategy_receipt_unavailable"):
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
            except RunConflict:
                raise StrategyBotError("strategy_cancelled") from None
            except Exception:
                receipt["error"] = "strategy_execution_failed"
                raise
            finally:
                if "content" in receipt or "error" in receipt:
                    if lease:
                        await self._active(row, journal)
                    saved = await asyncio.to_thread(
                        storage.create_object_if_absent,
                        key + ".result",
                        json.dumps(receipt, ensure_ascii=False).encode(),
                    )
                    if saved != ObjectCreateResult.CREATED:
                        raise StrategyBotError("strategy_receipt_unavailable")
            return content

        async def run():
            if not lease:
                return await exchange()
            try:
                async with lease.heartbeat():
                    return await exchange()
            finally:
                await lease.relinquish()

        chat = asyncio.create_task(run())
        self._chats.add(chat)
        chat.add_done_callback(self._finished)
        done, _ = await asyncio.wait({chat}, timeout=1)
        return chat.result() if done else None
