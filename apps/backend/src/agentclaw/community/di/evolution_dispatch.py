"""Existing Backend owns scheduling; the only plugin process is in ARCA."""

import asyncio
from contextlib import ExitStack
from functools import partial
from typing import Protocol

from injector import ProviderOf, inject

from agentclaw.community.api.evolution_run_service import (
    EvolutionRunServiceProtocol,
    RunConflict,
    key,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_collaborator.protocols import (
    CollaboratorServiceProtocol,
    resolve_explicit_permission_level,
    resolve_operable_permission_level,
)
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env

from . import clawevolve_tasks

logger = get_logger()


class SandboxExecutor(Protocol):
    def execute(self, claim: dict) -> dict: ...


class EvolutionDispatcher(LifecycleBase):
    native_request: clawevolve_tasks.Request | None = None

    @inject
    def __init__(
        self,
        config: EvolutionControlConfig,
        runs: ProviderOf[EvolutionRunServiceProtocol],
        bots: ProviderOf[BotRepository],
        collaborators: ProviderOf[CollaboratorServiceProtocol],
    ):
        self.config, self.runs, self.bots, self.collaborators = (
            config,
            runs,
            bots,
            collaborators,
        )
        self.task: asyncio.Task[None] | None = None
        self.resources = ExitStack()

    async def startup(self) -> None:
        c = self.config
        if not c.smoke_env or c.smoke_env != get_current_env() or self.task is not None:
            return
        from avernet_evolution.plugins.arca_agent import open_arca

        self.stop = asyncio.Event()
        if c.clawevolve_space and self.native_request is None:
            raise ValueError("ClawEvolve transport missing")
        if c.clawevolve_space and not c.smoke_strategy_image:
            self.task = asyncio.create_task(self._poll(None), name="rsi-clawevolve")
            return
        provider = self.resources.enter_context(
            open_arca(meeting_model=c.meeting_model)
        )
        self.task = asyncio.create_task(self._poll(provider), name="rsi-arca-dispatch")

    async def shutdown(self) -> None:
        if self.task is not None:
            self.stop.set()
            try:
                # Drain the bounded remote operation before closing its HTTP clients.
                await self.task
            finally:
                self.resources.close()
                self.task = None

    async def _poll(self, provider: SandboxExecutor | None) -> None:
        while not self.stop.is_set():
            try:
                if await self.dispatch_once(provider):
                    continue
            except Exception:
                logger.error("RSI journal unavailable; will retry polling")
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=3)
            except TimeoutError:
                pass

    def _authorize(
        self,
        row: dict,
        bots: BotRepository,
        collaborators: CollaboratorServiceProtocol,
        *,
        write: bool = False,
    ) -> None:
        c, p = self.config, row["payload"]
        if p.get("executor") == "clawevolve":
            if (
                (not c.clawevolve_enabled and not p.get("dispatched"))
                or not write
                or p["operator"] != p["bot"]["owner_id"]
                or p["space"] != c.clawevolve_space
            ):
                raise PermissionError("ClawEvolve owner or space changed")
        elif (
            p["strategy"]["image"],
            p["evaluator"]["image"],
            p.get("model", ""),
        ) != c.approved_profiles().get(p["profile"]):
            raise PermissionError("unapproved profile")
        b = BotAddressResolver(bots).resolve(
            bot_id=c.smoke_bot, entity_id=c.smoke_entity
        )
        if (b.entity_id, b.bot_id, b.current_owner_id) != tuple(
            p["bot"][k] for k in ("entity_id", "bot_id", "owner_id")
        ):
            raise PermissionError("Bot identity changed")
        resolve = (
            resolve_explicit_permission_level
            if write
            else resolve_operable_permission_level
        )
        level = resolve(
            collaborators,
            bot=b.bot,
            user_id=p["operator"],
            owner_id=b.current_owner_id,
        )
        if level < (PermissionLevel.ADMIN if write else PermissionLevel.MEMBER):
            raise PermissionError("operator no longer authorized")
        if write:
            assert_bot_mutable(b.bot)

    async def dispatch_once(self, provider: SandboxExecutor | None) -> bool:
        c = self.config
        if not c.smoke_env or c.smoke_env != get_current_env():
            return False
        with avernet_tenant_scope(c.builtin_data_tenant):
            service = self.runs.get()
            journal = service.journal_port()
            scope = key(c.smoke_env, c.builtin_data_tenant, c.smoke_entity, c.smoke_bot)
            if c.clawevolve_space and self.native_request:
                pending = await asyncio.to_thread(journal.native_due, scope)
                if pending:
                    await self._advance_native(journal, pending)
            row = await asyncio.to_thread(journal.claim, scope)
            if row is None:
                return False
            reason = "assignment_refused"
            try:
                if row["payload"].get("executor") == "clawevolve":
                    if self.native_request is None or not c.clawevolve_enabled:
                        raise PermissionError("ClawEvolve disabled")
                    await self._advance_native(journal, row)
                    return True
                if provider is None:
                    raise PermissionError("ARCA unavailable")
                bots, collaborators = self.bots.get(), self.collaborators.get()
                await asyncio.to_thread(self._authorize, row, bots, collaborators)
                claim = await asyncio.to_thread(service.assignment, row)
                reason = "execution_unconfirmed"
                output = await asyncio.to_thread(provider.execute, claim)
                reason = "result_refused"
                await asyncio.to_thread(
                    self._authorize,
                    row,
                    bots,
                    collaborators,
                    write=row["payload"]["stage"] == "strategy",
                )
                await service.finish(row, output["result"], output["sandbox"])
            except RunConflict:
                pass  # Expiry/cancellation fenced this attempt, including before any candidate write.
            except Exception:
                try:
                    await asyncio.to_thread(
                        journal.move, row, "failed", row["payload"] | {"reason": reason}
                    )
                except RunConflict:
                    pass
                logger.warning(
                    "RSI run %s stage %s: %s",
                    row["id"],
                    row["payload"]["stage"],
                    reason,
                )
            return True

    async def _advance_native(self, journal, row):
        assert self.native_request is not None
        authorize = partial(
            self._authorize, row, self.bots.get(), self.collaborators.get(), write=True
        )
        try:
            await clawevolve_tasks.advance(journal, self.native_request, row, authorize)
        except RunConflict:
            pass  # A concurrent stop or deadline will be reconciled on the next poll.
