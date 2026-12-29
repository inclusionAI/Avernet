"""Schedule and drain committed CLI delivery intents one package at a time."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from agentclaw.community.core.acli_clis.errors import (
    AcliBotNotRunningError,
    AcliEngineOutdatedError,
    AcliEngineUnsupportedError,
    AcliOperationFailedError,
)
from agentclaw.community.core.acli_clis.port import AcliPort, AcliPortError
from agentclaw.community.core.acli_clis.operations import (
    CANCEL_TASK_TYPE,
    OPERATION_TASK_DEADLINE_SECONDS,
    OPERATION_TASK_TYPE,
    AcliRuntime,
    OperationKind,
    OperationPayload,
    cancel_key,
    operation_key,
)
from agentclaw.community.core.acli_clis.repository.delivery import CliDelivery, CliDeliveryRepository
from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.caller_identity.contracts import CallerIdentityNotFoundError
from agentclaw.community.core.caller_identity.guard import load_bot
from agentclaw.community.core.mcp.services.cli_passport_scope import CliPassportScopeReconciler
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.core.task_queue.services.task_queue_service import TaskQueueService
from agentclaw.community.core.task_queue.types import Complete, Reschedule, TERMINAL_STATUSES, TaskOutcome
from agentclaw.community.core.mcp.services.cli_defaults import cli_set_scope
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope, get_current_avernet_tenant


if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = get_logger()
CLI_DELIVERY_TASK_TYPE = "acli.managed_delivery"
POLL_SECONDS = 5.0
_DRAIN_DEADLINE_SECONDS = 24 * 60 * 60
_BATCH_GRANT_TIMEOUT_SECONDS = 5.0


class ManagedCliDelivery:
    def __init__(
        self, *, repository: CliDeliveryRepository, tasks: TaskQueueService,
        reconciler: CliPassportScopeReconciler, bots: BotRepository, port: AcliPort,
        recompute_caller: Callable[[Mapping[str, Any]], None],
    ) -> None:
        self.repository = repository
        self._tasks = tasks
        self._reconciler = reconciler
        self._bots = bots
        self._port = port
        self.recompute_caller = recompute_caller

    @property
    def task_type(self) -> str:
        return CLI_DELIVERY_TASK_TYPE

    async def probe_draft(self, bot: Mapping[str, Any]) -> set[str]:
        return await self.probe(AcliRuntime(
            bot_id=str(bot["bot_id"]), owner_id=str(bot["owner_id"]),
            stage=PublishStage.DRAFT, engine=str(bot["active_engine"]),
        ))

    async def probe(self, runtime: AcliRuntime) -> set[str]:
        try:
            return {tool.name for tool in await self._port.list_tools(runtime) if tool.source == "market"}
        except AcliPortError as error:
            if error.code in {"not_running", "engine_unreachable", "timeout"}:
                raise AcliBotNotRunningError(error.code, "the bot has no reachable running container") from error
            if error.code == "engine_outdated":
                raise AcliEngineOutdatedError(error.code, error.message) from error
            if error.code == "engine_unsupported":
                raise AcliEngineUnsupportedError from error
            raise AcliOperationFailedError(error.code, error.message) from error

    async def committed(
        self, *, bot: Mapping[str, Any], actions: tuple[tuple[str, str], ...],
    ) -> None:
        if not actions:
            return
        added = {code for code, action in actions if action == "install"}
        if added:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(
                        self._reconciler.ensure_cli_grants, bot=bot,
                        items=[{"cli_code": code, "cli_name": code, "cli_desc": ""} for code in sorted(added)],
                    ),
                    timeout=_BATCH_GRANT_TIMEOUT_SECONDS,
                )
            except Exception as error:
                logger.warning("cli_batch_grant_failed bot_id=%s error_type=%s", bot["bot_id"], type(error).__name__)
        self._tasks.notify_committed_work()
        await asyncio.to_thread(self.recompute_caller, bot)

    def retry(self, *, bot: dict, code: str, actor_id: str) -> CliDelivery:
        item = self.repository.retry(
            scope=cli_set_scope(bot), bot_pk=int(bot["id"]), stage=PublishStage.DRAFT, code=code,
            signal=self.signal(bot, actor_id),
        )
        self._tasks.notify_committed_work()
        return item

    def signal(self, bot: dict, actor_id: str) -> Callable[[Session], None]:
        return self._tasks.keyed_signal(
            self.task_type,
            {
                "bot_pk": int(bot["id"]), "bot_id": str(bot["bot_id"]),
                "entity_id": stable_resource_owner_id(bot),
                "tenant": get_current_avernet_tenant(), "actor_id": actor_id,
                "stage": PublishStage.DRAFT.value,
            },
            _DRAIN_DEADLINE_SECONDS,
            key=operation_key(int(bot["id"]), PublishStage.DRAFT),
        )

    def current_task(self, *, bot_pk: int, stage: PublishStage):
        return self._tasks.find_by_idempotency_key(OPERATION_TASK_TYPE, operation_key(bot_pk, stage))

    def handle(self, payload: dict | None) -> TaskOutcome:
        if not payload:
            return Complete()
        with avernet_tenant_scope(payload["tenant"]):
            return self._drain_one(payload)

    def _drain_one(self, payload: dict) -> TaskOutcome:
        try:
            bot = load_bot(self._bots, bot_id=payload["bot_id"], entity_id=payload["entity_id"])
        except CallerIdentityNotFoundError:
            return Complete()
        bot_pk, stage = int(payload["bot_pk"]), PublishStage(payload["stage"])
        if int(bot["id"]) != bot_pk:
            return Complete()
        scope = cli_set_scope(bot)
        task = self.current_task(bot_pk=bot_pk, stage=stage)
        if task is not None:
            if (task.payload or {}).get("managed"):
                if not self.repository.is_task_bound(bot_pk=bot_pk, stage=stage, task=task):
                    self.repository.bind_task(scope=scope, bot_pk=bot_pk, stage=stage, task=task)
                if task.status in TERMINAL_STATUSES:
                    self.repository.settle(scope=scope, bot_pk=bot_pk, stage=stage, task=task)
            if task.status not in TERMINAL_STATUSES:
                return Reschedule(POLL_SECONDS)
        cancel = self._tasks.find_by_idempotency_key(CANCEL_TASK_TYPE, cancel_key(bot_pk, stage))
        if cancel is not None and cancel.status not in TERMINAL_STATUSES:
            return Reschedule(POLL_SECONDS)
        delivery = self.repository.next_pending(bot_pk=bot_pk, stage=stage)
        if delivery is None:
            return Complete(if_payload_unchanged=True)
        operation = OperationPayload(
            operation_id=delivery.operation_id, kind=OperationKind.OPERATION,
            action=delivery.action, cli_code=delivery.cli_code, bot_pk=bot_pk,
            bot_id=scope.bot_id, entity_id=scope.owner_id, owner_id=str(bot["owner_id"]),
            stage=stage, actor_id=str(payload["actor_id"]), enqueued_at=time.time(),
            engine=scope.engine_type, managed=True, tenant=str(payload["tenant"]),
        )
        started = self._tasks.enqueue(
            OPERATION_TASK_TYPE, operation.to_dict(), OPERATION_TASK_DEADLINE_SECONDS,
            idempotency_key=operation_key(bot_pk, stage),
        )
        if (started.record.payload or {}).get("operation_id") == operation.operation_id:
            self.repository.bind_task(scope=scope, bot_pk=bot_pk, stage=stage, task=started.record)
        return Reschedule(POLL_SECONDS)
