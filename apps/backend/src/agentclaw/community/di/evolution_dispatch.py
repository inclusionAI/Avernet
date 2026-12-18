"""Existing Backend owns scheduling; the only plugin process is in ARCA."""

import asyncio
from contextlib import ExitStack
from typing import Protocol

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
from injector import ProviderOf, inject

logger = get_logger()


class SandboxExecutor(Protocol):
    def execute(self, claim: dict) -> dict: ...


class EvolutionDispatcher(LifecycleBase):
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

    async def _poll(self, provider: SandboxExecutor) -> None:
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
        policy = c.delegation
        if policy and p["profile"] == policy.profile:
            if (
                not write
                or p["executor"] not in ("delegated", policy.legacy_executor)
                or p["strategy"]["ref"] != policy.strategy
                or p["evaluator"]["ref"] != policy.evaluator
                or p["evaluator"].get("image")
                or p["bot_env"] != c.smoke_env
            ):
                raise PermissionError("unapproved delegation")
        elif p.get("executor"):
            raise PermissionError("unexpected delegated executor")
        elif (
            p["strategy"]["image"],
            p["evaluator"].get("image", ""),
            p.get("model", ""),
        ) != c.approved_profiles().get(p["profile"]):
            raise PermissionError("unapproved profile")
        entity, bot_id = c.smoke_entity, c.smoke_bot
        if p.get("executor"):
            entity, bot_id = p["bot"]["entity_id"], p["bot"]["bot_id"]
            if row["scope"] != key(c.smoke_env, c.builtin_data_tenant, entity, bot_id):
                raise PermissionError("delegated Bot scope changed")
        b = BotAddressResolver(bots).resolve(bot_id=bot_id, entity_id=entity)
        if (b.entity_id, b.bot_id, b.current_owner_id) != tuple(
            p["bot"][k] for k in ("entity_id", "bot_id", "owner_id")
        ):
            raise PermissionError("Bot identity changed")
        if p.get("executor") and (
            p["space"] != str(b.bot.get("space_id"))
            or not c.native_allowed(c.smoke_env, c.builtin_data_tenant, b, p["operator"])
        ):
            raise PermissionError("delegated Bot scope changed")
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

    async def dispatch_once(self, provider: SandboxExecutor) -> bool:
        c = self.config
        if not c.smoke_env or c.smoke_env != get_current_env():
            return False
        with avernet_tenant_scope(c.builtin_data_tenant):
            service = self.runs.get()
            journal = service.journal_port()
            scope = key(c.smoke_env, c.builtin_data_tenant, c.smoke_entity, c.smoke_bot)
            extra = tuple(
                key(c.smoke_env, c.builtin_data_tenant, entity, bot)
                for entity, bot in c.delegated_targets()[1:]
            ) if c.delegation else ()
            row = await asyncio.to_thread(journal.claim, scope, delegated_scopes=extra)
            if row is None:
                return False
            reason = "assignment_refused"
            try:
                bots, collaborators = self.bots.get(), self.collaborators.get()
                delegated = bool(row["payload"].get("executor"))
                await asyncio.to_thread(
                    self._authorize,
                    row,
                    bots,
                    collaborators,
                    write=delegated,
                )
                claim = await asyncio.to_thread(service.assignment, row)
                if delegated:
                    # Only the trusted dispatcher supplies the expected ID, never sandbox output.
                    identify = getattr(provider, "delegated_task_id", None)
                    if not callable(identify):
                        raise ValueError("delegation unsupported by dispatcher")
                    expected = identify(claim["job"])
                    if not isinstance(expected, str) or not expected or len(expected) > 128:
                        raise ValueError("invalid delegated task identity")
                    row = row | {"expected_task_id": expected}
                    claim["job"]["task_id"] = expected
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
