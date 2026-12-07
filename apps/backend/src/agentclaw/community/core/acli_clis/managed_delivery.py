"""Schedule and drain committed CLI delivery intents one package at a time."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from agentclaw.community.core.acli_clis.arca_port import RuntimeContextPort
from agentclaw.community.core.acli_clis.bundle_packer import CliBundlePacker
from agentclaw.community.core.acli_clis.bundle_state import (
    MARKET_CLI_PLATFORM, CliBundleState, supports_market_bundle,
)
from agentclaw.community.core.acli_clis.operations import (
    CANCEL_TASK_TYPE,
    OPERATION_TASK_DEADLINE_SECONDS,
    OPERATION_TASK_TYPE,
    POLL_SECONDS,
    AcliAction,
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

from agentclaw.community.utils.env_utils import get_current_env

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = get_logger()
CLI_DELIVERY_TASK_TYPE = "acli.managed_delivery"
_DRAIN_DEADLINE_SECONDS = 24 * 60 * 60
_BATCH_GRANT_TIMEOUT_SECONDS = 5.0
_BUNDLE_RETRY_SECONDS = 60


class ManagedCliDelivery:
    def __init__(
        self, *, repository: CliDeliveryRepository, tasks: TaskQueueService,
        reconciler: CliPassportScopeReconciler, bots: BotRepository,
        recompute_caller: Callable[[Mapping[str, Any]], None],
        bundle_state: CliBundleState | None = None,
        packer: CliBundlePacker | None = None,
        contexts: RuntimeContextPort | None = None,
    ) -> None:
        self.repository = repository
        self._tasks = tasks
        self._reconciler = reconciler
        self._bots = bots
        self.recompute_caller = recompute_caller
        self._bundle_state = bundle_state
        self._packer = packer
        self._contexts = contexts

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
                    asyncio.to_thread(
                        self._reconciler.ensure_cli_grants, bot=bot,
                        items=[{"cli_code": code, "cli_name": code, "cli_desc": ""} for code in sorted(added)],
                    ),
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
        task = self.current_task(bot_pk=bot_pk, stage=stage)
        if task is not None:
            if (task.payload or {}).get("managed"):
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
            return self._seal_draft(bot, stage)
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

    def _seal_draft(self, bot: Mapping[str, Any], stage: PublishStage) -> TaskOutcome:
        complete = Complete(if_payload_unchanged=True)
        if (
            stage != PublishStage.DRAFT or not supports_market_bundle(bot)
            or self._bundle_state is None or self._packer is None or self._contexts is None
        ):
            return complete
        bot_pk = int(bot["id"])
        rows = self.repository.list(bot_pk=bot_pk, stage=stage)
        if any(row.status in {"pending", "running"} for row in rows.values()):
            return Reschedule(POLL_SECONDS)
        codes = self._bundle_state.desired(bot)
        if codes:
            # The archive covers the whole runtime. A failed removal or an
            # install whose removal has not yet been queued can leave extra tools.
            installed = {
                code for code, row in rows.items()
                if (row.action == AcliAction.INSTALL and row.status == "succeeded")
                or (row.action == AcliAction.UNINSTALL and row.status in {"failed", "cancelled"})
            }
            if installed != set(codes) or any(
                rows[code].action != AcliAction.INSTALL for code in codes
            ):
                return complete
        tenant, env = get_current_avernet_tenant(), get_current_env()
        try:
            if not codes:
                self._packer.clear_bot_bundle(tenant, env, bot_pk, stage, MARKET_CLI_PLATFORM)
                return complete
            owner_id = str(bot["owner_id"])
            context = self._contexts.resolve(
                bot_id=str(bot["bot_id"]), owner_id=owner_id, stage=stage.value,
            )
            info = context.conn_info
            if not (bot_uuid := info.get("bot_uuid")):
                return complete
            result = self._packer.pack_and_record_for_bot(
                bot_uuid=bot_uuid, device_affinity=info.get("device_affinity") or owner_id,
                tenant=tenant, env=env, bot_pk=bot_pk, stage=stage,
                platform_key=MARKET_CLI_PLATFORM, cli_codes=codes,
            )
            if result.status != "failed":
                return complete
            logger.warning("cli_draft_bundle_failed bot_pk=%s", bot_pk)
        except Exception as error:
            logger.warning("cli_draft_bundle_failed bot_pk=%s error_type=%s", bot_pk, type(error).__name__)
        return Reschedule(_BUNDLE_RETRY_SECONDS)
