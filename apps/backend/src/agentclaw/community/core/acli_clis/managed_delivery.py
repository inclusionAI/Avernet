"""Schedule and drain committed CLI delivery intents one package at a time."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from agentclaw.community.core.acli_clis.operations import (
    CANCEL_TASK_TYPE,
    OPERATION_TASK_DEADLINE_SECONDS,
    OPERATION_TASK_TYPE,
    POLL_SECONDS,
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
from agentclaw.community.core.repository.capability_desired_state_types import CliSetScope
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.core.task_queue.services.task_queue_service import TaskQueueService
from agentclaw.community.core.task_queue.types import Complete, Reschedule, TERMINAL_STATUSES, TaskOutcome
from agentclaw.community.core.workspace.skill_layout import runtime_layout_engine_for_bot
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope, get_current_avernet_tenant

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = get_logger()
CLI_DELIVERY_TASK_TYPE = "acli.managed_delivery"
_DRAIN_DEADLINE_SECONDS = 24 * 60 * 60
_BATCH_GRANT_TIMEOUT_SECONDS = 5.0


def cli_set_scope(bot: Mapping[str, Any]) -> CliSetScope:
    engine = str(bot.get("active_engine") or "")
    candidates = tuple(dict.fromkeys((runtime_layout_engine_for_bot(bot), engine)))
    return CliSetScope(str(bot["bot_id"]), stable_resource_owner_id(bot), engine, candidates)


class ManagedCliDelivery:
    def __init__(
        self, *, repository: CliDeliveryRepository, tasks: TaskQueueService,
        reconciler: CliPassportScopeReconciler, bots: BotRepository,
    ) -> None:
        self.repository = repository
        self._tasks = tasks
        self._reconciler = reconciler
        self._bots = bots

    @property
    def task_type(self) -> str:
        return CLI_DELIVERY_TASK_TYPE

    async def queue(
        self, *, bot: dict, actions: tuple[tuple[str, str], ...], actor_id: str,
        explicit: bool = False,
    ) -> dict[str, CliDelivery]:
        if not actions:
            return {}
        added = {code for code, action in actions if action == "install"}
        if added:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._reconciler.ensure_cli_grants, bot=bot, cli_codes=added),
                    timeout=_BATCH_GRANT_TIMEOUT_SECONDS,
                )
            except Exception as error:
                logger.warning("cli_batch_grant_failed bot_id=%s error_type=%s", bot["bot_id"], type(error).__name__)
        items = await asyncio.to_thread(
            self.repository.prepare, scope=cli_set_scope(bot), bot_pk=int(bot["id"]), stage=PublishStage.DRAFT,
            actions=actions, explicit=explicit, signal=self._signal(bot, actor_id),
        )
        if any(item.status in {"pending", "running"} for item in items.values()):
            self._tasks.notify_committed_work()
        return items

    def retry(self, *, bot: dict, code: str, actor_id: str) -> CliDelivery:
        item = self.repository.retry(
            scope=cli_set_scope(bot), bot_pk=int(bot["id"]), stage=PublishStage.DRAFT, code=code,
            signal=self._signal(bot, actor_id),
        )
        self._tasks.notify_committed_work()
        return item

    def _signal(self, bot: dict, actor_id: str) -> Callable[[Session], None]:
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
        runtime = dict(scope=scope, bot_pk=bot_pk, stage=stage)
        task = self.current_task(bot_pk=bot_pk, stage=stage)
        if task is not None:
            if (task.payload or {}).get("managed"):
                self.repository.bind_task(**runtime, task=task)
                if task.status in TERMINAL_STATUSES:
                    self.repository.settle(**runtime, task=task)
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
            self.repository.bind_task(**runtime, task=started.record)
        return Reschedule(POLL_SECONDS)
