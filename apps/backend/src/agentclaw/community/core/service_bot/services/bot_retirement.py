"""Opt-in administrative orchestration; ordinary lifecycle callers are unchanged."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from typing import Any

from injector import inject

from agentclaw.community.core.access.admin_scopes import super_admin
from agentclaw.community.core.bot_management.bot_service_protocol import BotServiceProtocol
from agentclaw.community.core.bot_management.owner_handoff.guard import assert_bot_mutable
from agentclaw.community.core.bot_management.owner_handoff.contracts import HandoffError
from agentclaw.community.core.bot_management.services.bot_service import BotOperationNotAllowedError
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.platform import TaskQueueRepositoryProtocol
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.service_bot.bot_retirement_protocol import BotRetirementProtocol
from agentclaw.community.core.service_bot.errors import BotRetirementError
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.bot_publish_service import BotPublishService
from agentclaw.community.core.service_bot.services.publish_approval_service import PublishApprovalService
from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowService
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.services.task_queue_service import TaskQueueService
from agentclaw.community.core.task_queue.types import Complete, Fail, Reschedule, TaskOutcome, TaskRecord
from agentclaw.community.di.config import TaskQueueConfig, TaskQueueWorkerConfig
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope, get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

logger = logging.getLogger(__name__)
RETIRE_TASK = "service_bot.admin.retire.v2"
LEGACY_RETIRE_TASK = "service_bot.admin.retire"
_SAFE_STATUSES = {PublishStatus.DRAFT, PublishStatus.VALIDATING, PublishStatus.SUCCESS,
                  PublishStatus.RELEASED, PublishStatus.UPGRADED, PublishStatus.FAILED}


class BotRetirementService(BotRetirementProtocol):
    @inject
    def __init__(
        self, bots: BotRepository, lifecycle: BotServiceProtocol,
        publications: BotPublishRepositoryProtocol, publish: BotPublishService,
        flow: PublishFlowService, approval: PublishApprovalService,
        queue: TaskQueueService, tasks: TaskQueueRepositoryProtocol,
        config: TaskQueueConfig, worker_config: TaskQueueWorkerConfig,
    ):
        self.bots, self.lifecycle, self.publications = bots, lifecycle, publications
        self.publish, self.flow, self.approval = publish, flow, approval
        self.queue, self.tasks = queue, tasks
        self.config, self.worker_config = config, worker_config

    @staticmethod
    def _authorize(actor_id: str) -> None:
        if not actor_id or actor_id == "anonymous" or actor_id not in super_admin():
            raise BotRetirementError("Super administrator permission required", 403)

    def _preflight(
        self, bot: dict, *, delete_after_offline: bool = False, check_deletion: bool = True,
    ) -> list:
        try:
            assert_bot_mutable(bot)
            if check_deletion and (bot.get("bot_type") == "personal" or delete_after_offline):
                self.lifecycle.validate_delete_bot(bot["bot_id"], str(bot["owner_id"]))
        except (BotOperationNotAllowedError, HandoffError) as exc:
            raise BotRetirementError(str(exc)) from exc
        if bot.get("bot_type") not in {"personal", "service"}:
            raise BotRetirementError("Only personal and service Bots are supported")
        if bot.get("status") not in {"ACTIVE", "FAILED", "RECYCLED"}:
            raise BotRetirementError("Bot lifecycle is in progress")
        # Run all existing deletion protections BEFORE taking the online runtime down.
        if bot["bot_type"] != "service":
            return []
        records = self.publications.list_retirement_candidates(bot["id"], get_current_env())
        if len(records) > 100:
            raise BotRetirementError("Publication history requires manual review")
        for record in records:
            ext = record.ext or {}
            if record.status not in _SAFE_STATUSES or (ext.get("restart") or {}).get("restarting"):
                raise BotRetirementError("Publication operation is in progress")
            if ((ext.get("digital_employee_approval") or {}).get("status")) in {"SUBMITTING", "APPROVING"}:
                raise BotRetirementError("Digital employee approval is in progress")
        # Do not take a Bot offline when the existing deletion contract cannot finish it.
        if delete_after_offline and not any(
            r.status in {PublishStatus.DRAFT, PublishStatus.VALIDATING, PublishStatus.SUCCESS}
            for r in records
        ):
            raise BotRetirementError("No deletable draft or offline-able publication")
        return records

    def submit(
        self, *, actor_id: str, bot_id: str, owner_id: str, reason: str,
        delete_after_offline: bool = False,
    ) -> dict[str, Any]:
        self._authorize(actor_id)
        if type(delete_after_offline) is not bool:
            raise BotRetirementError("delete_after_offline must be a boolean", 400)
        if not reason.strip() or len(reason) > 1000:
            raise BotRetirementError("A reason of 1 to 1000 characters is required", 400)
        if not self.worker_config.enabled:
            raise BotRetirementError("Task queue worker is disabled", 503)
        bot = self.bots.get_by_id_and_owner(bot_id, owner_id)
        if not bot:
            raise BotRetirementError("Bot not found", 404)
        self._preflight(bot, delete_after_offline=delete_after_offline)
        tenant = get_current_avernet_tenant()
        # One retirement per tenant/deployment: even many administrator calls
        # cannot fill the shared worker pool with long destructive operations.
        key = hashlib.sha256(tenant.encode()).hexdigest()
        task, created = self.queue.enqueue(
            RETIRE_TASK,
            {"bot_id": bot_id, "owner_id": owner_id, "bot_pk": bot["id"],
             "actor_id": actor_id, "reason": reason, "tenant": tenant,
             "bot_type": bot["bot_type"],
             "delete_after_offline": delete_after_offline},
            deadline_seconds=86400, idempotency_key=f"admin-retire:{key}",
        )
        if task.payload["bot_pk"] != bot["id"] or task.payload["owner_id"] != owner_id:
            raise BotRetirementError("Another Bot retirement is already active")
        if bot["bot_type"] == "service" and task.payload.get("delete_after_offline", False) != delete_after_offline:
            raise BotRetirementError("Active retirement has a different deletion mode")
        logger.warning("BOT_ADMIN_RETIRE actor_id=%r owner_id=%r bot_id=%r reason=%r operation_id=%s created=%s delete_after_offline=%s",
                       actor_id, owner_id, bot_id, reason, task.id, created, delete_after_offline)
        return self._view(task)

    @staticmethod
    def _view(task: TaskRecord) -> dict[str, Any]:
        return {"operation_id": task.id, "status": task.status.value,
                "bot_id": task.payload["bot_id"], "owner_id": task.payload["owner_id"],
                "actor_id": task.payload["actor_id"], "reason": task.payload["reason"],
                "delete_after_offline": task.payload.get("delete_after_offline"),
                "error": task.last_error}

    def status(self, *, actor_id: str, operation_id: int) -> dict[str, Any]:
        self._authorize(actor_id)
        task = self.tasks.get_by_id(operation_id)
        if (not task or task.task_type not in {RETIRE_TASK, LEGACY_RETIRE_TASK} or task.env != get_current_env()
                or task.app != self.config.app
                or task.payload.get("tenant") != get_current_avernet_tenant()):
            raise BotRetirementError("Operation not found", 404)
        return self._view(task)

    def step(self, payload: dict) -> TaskOutcome:
        """At most one lifecycle mutation per delivery; no sleeps or inventory scans."""
        self._authorize(payload["actor_id"])
        with avernet_tenant_scope(payload["tenant"]):
            bot = self.bots.get_by_id_and_owner(payload["bot_id"], payload["owner_id"])
            if not bot:
                # A handoff is not deletion. Never follow a new Owner or a replacement Bot.
                current = self.bots.get_by_id(payload["bot_id"])
                if current:
                    raise BotRetirementError("Bot ownership or identity changed")
                return Complete()
            if bot["id"] != payload["bot_pk"]:
                raise BotRetirementError("Bot identity changed")
            if payload.get("bot_type", bot["bot_type"]) != bot["bot_type"]:
                raise BotRetirementError("Bot type changed")
            # Missing legacy flags must never authorize implicit service deletion.
            delete_after_offline = payload.get("delete_after_offline", False)
            if type(delete_after_offline) is not bool:
                raise BotRetirementError("Invalid persisted deletion mode")
            records = self._preflight(bot, delete_after_offline=delete_after_offline, check_deletion=False)
            if bot["bot_type"] == "personal":
                if not self.lifecycle.delete_bot(bot["bot_id"], payload["owner_id"]):
                    raise BotRetirementError("Bot deletion was not acknowledged")
                return Complete()
            return asyncio.run(self._service_step(records, payload["actor_id"], delete_after_offline))

    async def _service_step(self, records: list, actor: str, delete_after_offline: bool) -> TaskOutcome:
        for record in records:
            if record.status == PublishStatus.SUCCESS:
                # Keep the real operator: never impersonate the Owner to skip approval.
                state = (record.ext or {}).get("approval") or {}
                if state.get("action") == "offline" and state.get("status") in {"DISAGREED", "CANCEL", "ERROR"}:
                    raise BotRetirementError("Offline approval was not granted")
                if state.get("action") == "offline" and state.get("status") in {"PROCESSING", "AGREED"}:
                    # The existing approval callback owns its durable offline
                    # trigger. Do not open a second approval while it runs.
                    return Reschedule(30)
                approval = await self.approval.check_and_process_offline_approval(record, actor)
                if approval.should_approval:
                    if approval.status in {"DISAGREED", "CANCEL", "ERROR"}:
                        raise BotRetirementError("Offline approval was not granted")
                    return Reschedule(30)
                await self.publish.offline_publish(record.id, operator_id=actor)
                return Reschedule(10)
            if delete_after_offline and record.status == PublishStatus.VALIDATING:
                await self.publish.offline_publish(record.id, operator_id=actor)
                return Reschedule(10)
        # Offline-only releases online bindings, leaving draft/verify/eval intact.
        # Deletion uses the strict path for every stage before the legacy delete
        # helper, whose verify cleanup alone would otherwise be best-effort.
        for record in records:
            bindings = (record.ext or {}).get("binding") or {}
            for stage in (("online", "verify", "eval") if delete_after_offline else ("online",)):
                binding_id = bindings.get(stage)
                if not binding_id:
                    continue
                binding = self.publish.get_device_binding_by_id(binding_id)
                if not binding:
                    raise BotRetirementError("Publication binding is missing; manual review required")
                if binding.status == "RELEASED":
                    continue
                if not binding.device_id:
                    raise BotRetirementError("Publication device is missing; manual review required")
                result = await self.flow.execute_offline_destroy(record.id, stage, operator=actor)
                if not result.get("success"):
                    raise BotRetirementError("Publication release was not acknowledged")
                return Reschedule(10)
        if not delete_after_offline:
            return Complete()
        drafts = [r for r in records if r.status == PublishStatus.DRAFT]
        if not drafts:
            raise BotRetirementError("No deletable draft after offline")
        draft = max(drafts, key=lambda r: (r.version or 0, r.id))
        if not self.publish.delete_service_bot(draft.id):
            raise BotRetirementError("Service Bot deletion was not acknowledged")
        return Complete()


class BotRetirementLifecycle(LifecycleBase):
    """Lazy registration: no new DB reads, timers or work on ordinary requests."""
    task_type = RETIRE_TASK

    def __init__(self, registry: HandlerRegistry, service: Callable[[], BotRetirementService]):
        self.registry, self.service = registry, service

    async def bootstrap(self) -> None:
        self.registry.register(self)
        self.registry.register(_LegacyBotRetirementHandler(self.registry, self.service))

    def handle(self, payload: dict | None) -> TaskOutcome:
        if not isinstance(payload, dict):
            return Fail("Missing retirement payload")
        try:
            return self.service().step(payload)
        except (BotRetirementError, BotOperationNotAllowedError, HandoffError) as exc:
            return Fail(str(exc))


class _LegacyBotRetirementHandler(BotRetirementLifecycle):
    """Pre-flag jobs resume as service offline only, never implicit deletion."""
    task_type = LEGACY_RETIRE_TASK
