"""Application facade for service-Bot publication OpenAPI operations.

The legacy HTTP router accepts a bare ``publish_id`` and lets interceptors recover
the Bot afterwards.  The public contract is stricter: every operation first
resolves the tenant-scoped Bot, authorizes the actor, and then proves that the
publication belongs to that exact Bot and environment before touching a domain
service.  That relation check is the IDOR boundary for publication identifiers.
"""

from __future__ import annotations

from agentclaw.community.core.service_bot.services.publish_flow.publish_failure import project_failure
from agentclaw.community.core.service_bot.types import PublishStage

import copy
import asyncio
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_collaborator.protocols import (
    resolve_operable_permission_level,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_lock_service import (
    CollaboratorLockService,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_service import (
    CollaboratorService,
)
from agentclaw.community.core.bot_inventory.policies.combo_policy import (
    assert_service_upgrade,
)
from agentclaw.community.core.bot_management.services.bot_service import BotService
from agentclaw.community.core.bot_management.engines.registry import resolve_published_status_ext
from agentclaw.community.core.devices.errors import (
    DeviceServiceError,
    InvalidDeviceStatusError,
)
from agentclaw.community.core.devices.models import OperatorContext
from agentclaw.community.core.devices.services.device_instance_service import (
    BindingNotFoundError,
    BotPublishNotFoundError,
    BotOnlinePublicationNotFoundError,
    InstanceHealthStatus,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.bot_management.errors import BotAddressNotFoundError
from agentclaw.community.core.repository.protocols.identity import UserListRepositoryProtocol
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishStatus,
)
from agentclaw.community.core.service_bot.protocols import ServiceRuntimeDevicePort
from agentclaw.community.core.service_bot.errors import (
    ServiceContainerConflictError,
    ServiceContainerNotFoundError,
    ServiceContainerUpstreamError,
    ServicePublicationConflictError,
    ServicePublicationLockedError,
    ServicePublicationNotFoundError,
    ServicePublicationStaleVersionError,
    ServicePublicationUnsupportedError,
    ServicePublicationGateBlockedError,
    ServicePublicationGatePendingError,
)
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    BotPublishService,
)
from agentclaw.community.core.service_bot.services.service_publication_facade_rollback_mixin import ServicePublicationFacadeRollbackMixin
from agentclaw.community.core.service_bot.services.service_publication_facade_scale_mixin import ServicePublicationFacadeScaleMixin
from agentclaw.community.core.service_bot.services.publish_exceptions import (
    PublishNotFoundError,
    PublishStatusInvalidError,
    UpgradeDraftRestartError,
)
from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError
from agentclaw.community.core.service_bot.services.publish_approval_service import (
    PublishApprovalService,
)
from agentclaw.community.core.service_bot.services.publish_flow.stage_status_mixin import (
    progress_stage_order,
)
from agentclaw.community.core.service_bot.services.publish_flow_service import (
    PublishFlowService,
)
from agentclaw.community.core.service_bot.types import (
    can_reset_to_draft_from_records,
    can_upgrade_publication_from_records,
    retreat_stage_for_status,
)
from agentclaw.community.plugin_api.service_bot_eval import (
    ServiceBotEvalContext,
    ServiceBotEvalPlugin,
)
from agentclaw.community.utils.env_utils import get_current_env


_DEPLOYING = {
    PublishStatus.BUILDING.value,
    PublishStatus.BUILT.value,
    PublishStatus.VALIDATE_PUB.value,
    PublishStatus.ONLINE_PUB.value,
}

@dataclass(frozen=True)
class _ServiceEditLockInfo:
    """Public lock projection enriched with service-draft applicability."""

    lock: Any
    holder_name: str | None
    has_collaborators: bool
    is_owner: bool
    need_lock: bool


class ServicePublicationFacade(ServicePublicationFacadeRollbackMixin, ServicePublicationFacadeScaleMixin):
    """One authorization and projection boundary for service publications."""

    def __init__(
        self,
        bot_repo: BotRepository,
        publish_repo: BotPublishRepositoryProtocol,
        publish_service: BotPublishService,
        flow_service: PublishFlowService,
        approval_service: PublishApprovalService,
        collaborator_service: CollaboratorService,
        lock_service: CollaboratorLockService,
        bot_service: BotService,
        device_service: ServiceRuntimeDevicePort,
        eval_gate: ServiceBotEvalPlugin,
        user_list_repo: UserListRepositoryProtocol | None = None,
    ) -> None:
        self._bot_repo = bot_repo
        self._publish_repo = publish_repo
        self._publish_service = publish_service
        self._flow_service = flow_service
        self._approval_service = approval_service
        self._collaborator_service = collaborator_service
        self._lock_service = lock_service
        self._bot_service = bot_service
        self._device_service = device_service
        self._eval_gate = eval_gate
        self._user_list_repo = user_list_repo

    def _resolve_bot(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
        required_level: PermissionLevel = PermissionLevel.MEMBER,
        require_service: bool = True,
        entity_id: str | None = None,
    ) -> tuple[dict[str, Any], PermissionLevel]:
        """Resolve the bot, adjudicate the caller, and return both.

        **The bar stays here even though all 16 routes now declare it as a
        ``Check`` row.** It was removed on the reasoning that ``bot_access``
        adjudicates first and a bar written twice is a bar that can drift —
        which is true, and not the whole picture. This method sits behind
        :class:`ServicePublicationFacadeProtocol`, whose Service API contract
        says in as many words: *"Resolve, authorize and orchestrate service-Bot
        publication operations."* Deleting the refusal left that contract
        claiming a behaviour the implementation no longer had, while every
        signature kept the ``actor_id`` that implies it. ``AGENTS.md`` makes
        contracts the authority for inter-component behaviour, so the
        divergence is the defect — not the duplication.

        Verified before restoring: nothing outside ``openapi_v1`` calls this
        protocol today, so no caller was actually unguarded. That is a reason
        the removal was not an incident, not a reason it was correct — a
        contract is a promise to future callers too, and a background consumer
        or a second adapter would inherit the gap silently. Raised as a P2 in
        #1366 round 4.

        So both gates run, at the same bar, and the row is still honest: for
        ``/openapi/v1`` the seam is the *declared* authority and refuses first;
        this is the transport-agnostic one the Service API promises. Same shape
        as ``skill_query_service`` and ``skill_set_management_service``.

        ``level`` is returned as well as enforced, because it answers a second
        question the bar does not: :meth:`_actions` reports what the caller may
        *do* with a publication, and an OWNER sees ``delete`` on an unpublished
        draft where a MEMBER does not. That projection is not authorization —
        it never permits anything.

        The ``require_service`` refusal is a bot-type answer, not a
        collaborator one, and the surface still reports it separately.
        """
        try:
            bot = dict(BotAddressResolver(self._bot_repo).resolve(
                bot_id=bot_id, entity_id=entity_id, legacy_owner_id=owner_id,
            ).bot)
        except BotAddressNotFoundError as exc:
            raise ServicePublicationNotFoundError("bot not found") from exc

        level = resolve_operable_permission_level(
            self._collaborator_service,
            bot=bot,
            user_id=actor_id,
            owner_id=str(bot["owner_id"]),
            env=get_current_env(),
        )
        if level < required_level:
            # COSEC: mask authorization failures as absence to prevent Bot-ID probing.
            raise ServicePublicationNotFoundError("bot not found")
        if require_service and bot.get("bot_type") != "service":
            raise ServicePublicationUnsupportedError("bot is not a service bot")
        return bot, level

    def _resolve_publication(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
        required_level: PermissionLevel = PermissionLevel.MEMBER,
    ) -> tuple[dict[str, Any], BotPublishRecord, PermissionLevel]:
        bot, level = self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=required_level,
        )
        publication = self._publish_repo.get_by_id(publication_id)
        # COSEC: a publication id is never authority. Bind it to the already
        # tenant-scoped Bot PK, source id and runtime environment before use.
        if (
            publication is None
            or publication.source_bot_pk != bot["id"]
            or publication.source_bot_id != bot_id
            or publication.env != get_current_env()
        ):
            raise ServicePublicationNotFoundError("publication not found")
        return bot, publication, level

    @staticmethod
    def _product_status(record: BotPublishRecord) -> str:
        status = record.status
        if status == PublishStatus.DRAFT.value:
            return "draft"
        if status in _DEPLOYING or status == PublishStatus.FAILED.value:
            return "deploying"
        if status == PublishStatus.VALIDATING.value:
            return "prestable"
        if status == PublishStatus.SUCCESS.value:
            return "running"
        if status == PublishStatus.RELEASED.value:
            return "offline"
        raise ServicePublicationConflictError("publication is historical")

    @staticmethod
    def _deployment(record: BotPublishRecord) -> dict[str, Any] | None:
        status = record.status
        if status not in _DEPLOYING and status != PublishStatus.FAILED.value:
            return None
        source_status = str((record.ext or {}).get("source_status") or "")
        effective = source_status if status == PublishStatus.FAILED.value else status
        if effective in {
            PublishStatus.BUILDING.value,
            PublishStatus.BUILT.value,
            PublishStatus.VALIDATE_PUB.value,
        }:
            action, target = "publish_staging", "prestable"
        elif effective == PublishStatus.ONLINE_PUB.value:
            action, target = "publish_online", "running"
        elif effective == PublishStatus.SUCCESS.value:
            action, target = "restart_publish", "running"
        else:
            action, target = "publish_staging", "prestable"
        failure = project_failure(record)
        return {
            "action": action,
            "target": target,
            "status": "failed" if status == PublishStatus.FAILED.value else "running",
            "error_message": failure.message if failure else None,
            "failure": failure.model_dump(mode="json") if failure else None,
            "started_at": record.gmt_modified,
            "finished_at": (
                record.gmt_modified if status == PublishStatus.FAILED.value else None
            ),
        }

    @staticmethod
    def _approval(record: BotPublishRecord) -> dict[str, Any] | None:
        approval = (record.ext or {}).get("approval")
        if not isinstance(approval, dict):
            return None
        return {
            "required": True,
            "status": approval.get("status"),
            "approval_id": approval.get("puid"),
            "approval_url": approval.get("approval_url"),
        }

    def _actions(
        self,
        record: BotPublishRecord,
        *,
        level: PermissionLevel,
        all_records: Iterable[BotPublishRecord],
    ) -> list[str]:
        if level < PermissionLevel.MEMBER:
            return []
        actions: list[str] = []
        if record.status == PublishStatus.DRAFT.value:
            actions.append("publish_staging")
            if level >= PermissionLevel.OWNER and not any(
                item.status == PublishStatus.SUCCESS.value for item in all_records
            ):
                actions.append("delete")
        elif record.status == PublishStatus.VALIDATING.value:
            actions.extend(("publish_online", "restart_publish", "cancel_staging"))
        elif record.status == PublishStatus.SUCCESS.value:
            if level >= PermissionLevel.ADMIN and can_upgrade_publication_from_records(
                record, all_records
            ):
                actions.append("upgrade")
            actions.extend(("restart_publish", "offline"))
        elif record.status == PublishStatus.FAILED.value:
            actions.append("retry")
            # 版本最新性守卫（宽口径）：只有 max(version, id) 的失败记录才下
            # 发 reset_to_draft；旧失败记录是「新者胜」机制下的历史行，
            # 翻回草稿只会产生被动作解析静默忽略的僵尸草稿
            # （OpenSpec add-reset-draft-newer-version-guard，design D1/D2）。
            allowed, _ = can_reset_to_draft_from_records(record, all_records)
            if allowed:
                actions.append("reset_to_draft")
        return actions

    def _project(
        self,
        record: BotPublishRecord,
        *,
        level: PermissionLevel,
        all_records: list[BotPublishRecord],
    ) -> dict[str, Any]:
        live = max(
            (
                item
                for item in all_records
                if item.status == PublishStatus.SUCCESS.value
            ),
            key=lambda item: ((item.version or 0), (item.id or 0)),
            default=None,
        )
        result = {
            "bot_id": record.source_bot_id,
            "publication_id": record.id,
            "card_id": f"service:{record.source_bot_id}:{record.id}",
            "version": record.version or 0,
            "status": self._product_status(record),
            "internal_status": record.status,
            "live_version": live.version if live else None,
            "deployment": self._deployment(record),
            "approval": self._approval(record),
            "available_actions": self._actions(
                record, level=level, all_records=all_records
            ),
            "created_at": record.gmt_create,
            "updated_at": record.gmt_modified,
        }

        ext = resolve_published_status_ext(record, public=True)
        if ext:
            result["ext"] = ext
        return result

    @staticmethod
    def _visible_records(records: list[BotPublishRecord]) -> list[BotPublishRecord]:
        candidates = [
            record
            for record in records
            if record.status != PublishStatus.UPGRADED.value
        ]
        released = max(
            (
                record
                for record in candidates
                if record.status == PublishStatus.RELEASED.value
            ),
            key=lambda item: ((item.version or 0), (item.id or 0)),
            default=None,
        )
        candidates = [
            record
            for record in candidates
            if record.status != PublishStatus.RELEASED.value or record is released
        ]
        candidates.sort(
            key=lambda item: ((item.version or 0), (item.id or 0)), reverse=True
        )
        return candidates[:2]

    def list_publications(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]:
        bot, level = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        records = self._publish_repo.list_by_source_bot(bot["id"], get_current_env())
        cards = [
            self._project(record, level=level, all_records=records)
            for record in self._visible_records(records)
        ]
        return {"bot_id": bot_id, "items": cards}

    def list_containers(
        self, bot_id: str, *, actor_id: str, owner_id: str,
        allow_unpublished: bool = False,
    ) -> dict[str, Any]:
        """Return live service-Bot instances after collaborator authorization."""
        self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        try:
            result = self._device_service.get_instances_by_bot(
                bot_id=bot_id,
                health_check=True,
            )
        except BotOnlinePublicationNotFoundError as exc:
            if allow_unpublished:
                return {"bot_id": bot_id, "instances": []}
            raise ServiceContainerConflictError("service runtime is not live") from exc
        except (BotPublishNotFoundError, BindingNotFoundError) as exc:
            raise ServiceContainerConflictError("service runtime is not live") from exc
        except (DeviceServiceError, BaasServiceError) as exc:
            raise ServiceContainerUpstreamError("container provider failed") from exc
        return {"bot_id": bot_id, "instances": result.get("devices", [])}

    def restart_container(
        self,
        bot_id: str,
        instance_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Restart one abnormal live instance; only the Bot owner may do so."""
        self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.OWNER,
        )
        current = self.list_containers(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        instance = next(
            (
                item
                for item in current["instances"]
                if item.get("device_uuid") == instance_id
            ),
            None,
        )
        # COSEC: bind the path instance id to the authorized Bot's live device
        # inventory before forwarding it to BaaS; an instance id is not authority.
        if instance is None:
            raise ServiceContainerNotFoundError("container not found")
        if instance.get("health_status") != InstanceHealthStatus.ABNORMAL:
            raise ServiceContainerConflictError("only abnormal containers may restart")

        operator = OperatorContext(
            staff_id=actor_id,
            staff=actor_id,
            nick_name=actor_id,
            operator_name=actor_id,
        )
        try:
            result = self._device_service.restart_device_by_bot(
                bot_id=bot_id,
                device_uuid=instance_id,
                operator=operator,
            )
        except (BotPublishNotFoundError, BindingNotFoundError) as exc:
            raise ServiceContainerConflictError("service runtime is not live") from exc
        except InvalidDeviceStatusError as exc:
            raise ServiceContainerNotFoundError("container not found") from exc
        except (DeviceServiceError, BaasServiceError) as exc:
            raise ServiceContainerUpstreamError("container provider failed") from exc
        return {
            "bot_id": bot_id,
            "instance_id": instance_id,
            "publish_id": result.get("publish_id"),
            "accepted": True,
        }

    def get_publication(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        bot, record, level = self._resolve_publication(
            bot_id, publication_id, actor_id=actor_id, owner_id=owner_id
        )
        records = self._publish_repo.list_by_source_bot(bot["id"], get_current_env())
        return self._project(record, level=level, all_records=records)

    def convert_to_service(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]:
        bot, _ = self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.OWNER,
            require_service=False,
        )
        if bot.get("bot_type") == "service":
            raise ServicePublicationConflictError("bot is already a service bot")
        decision = assert_service_upgrade(str(bot.get("active_engine") or ""))
        if bot.get("bot_type") == "desktop" or not decision.ok:
            raise ServicePublicationUnsupportedError(
                decision.reason or "local bots cannot be serviced"
            )
        result = self._publish_service.upgrade_bot_to_service(
            bot_id=bot_id, owner_id=bot["owner_id"], audit_operator_id=actor_id
        )
        record = result.get("publish_record")
        if record is None:
            records = self._publish_repo.list_by_source_bot(
                bot["id"], get_current_env()
            )
            record = max(
                records,
                key=lambda item: (item.version or 0, item.id or 0),
                default=None,
            )
        if record is None:
            raise ServicePublicationConflictError(
                "service conversion did not create a publication"
            )
        return self.get_publication(
            bot_id,
            record.id,
            actor_id=actor_id,
            owner_id=owner_id,
        )

    def upgrade_publication(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Create the next draft from one live service-Bot publication."""
        bot, record, _ = self._resolve_publication(
            bot_id,
            publication_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.ADMIN,
        )
        if (
            record.status != PublishStatus.SUCCESS.value
            or not self._publish_service.can_upgrade_publish(record.id)
        ):
            raise ServicePublicationConflictError("publication cannot be upgraded")

        try:
            created = self._publish_service.upgrade_publish(
                publish_id=record.id,
                owner_id=bot["owner_id"],
            )
        except UpgradeDraftRestartError as exc:
            # The draft remains available through get/list lifecycle; retain the
            # public API's existing upstream failure envelope.
            raise ServiceContainerUpstreamError(
                f"draft {exc.draft_record.id} created but restart submission failed"
            ) from exc
        except (PublishNotFoundError, PublishStatusInvalidError) as exc:
            # The record may have changed between the projection check and the
            # domain write. Expose that race as the same stable state conflict.
            raise ServicePublicationConflictError(
                "publication cannot be upgraded"
            ) from exc

        return self.get_publication(
            bot_id,
            created.id,
            actor_id=actor_id,
            owner_id=owner_id,
        )

    @staticmethod
    def _service_config(bot: dict[str, Any]) -> dict[str, Any]:
        ext = bot.get("ext") or {}
        if isinstance(ext, str):
            try:
                ext = json.loads(ext)
            except (json.JSONDecodeError, TypeError):
                ext = {}
        if not isinstance(ext, dict):
            return {}
        config = ext.get("service_bot_config") or {}
        return config if isinstance(config, dict) else {}

    def get_service_config(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]:
        bot, _ = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        config = self._service_config(bot)
        return {
            "bot_id": bot_id,
            "should_approval": config.get("should_approval") is True,
        }

    def update_service_config(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
        should_approval: bool,
    ) -> dict[str, Any]:
        bot, _ = self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.OWNER,
        )
        config = {
            **self._service_config(bot),
            "should_approval": should_approval,
        }
        # COSEC: write through the owner-scoped Bot service after the live Owner
        # permission check above; caller-supplied owner_id is not direct authority.
        self._bot_service.update_bot_ext(
            bot_id,
            bot["owner_id"],
            {"service_bot_config": config},
        )
        return {"bot_id": bot_id, "should_approval": should_approval}

    def _require_status(
        self, record: BotPublishRecord, *allowed: PublishStatus
    ) -> None:
        if record.status not in {status.value for status in allowed}:
            raise ServicePublicationConflictError("invalid publication state")

    def _resolve_action_record(
        self,
        bot_id: str,
        *statuses: PublishStatus,
        actor_id: str,
        owner_id: str,
        required_level: PermissionLevel = PermissionLevel.MEMBER,
    ) -> tuple[dict[str, Any], BotPublishRecord]:
        bot, _ = self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=required_level,
        )
        allowed = {status.value for status in statuses}
        records = self._publish_repo.list_by_source_bot(bot["id"], get_current_env())
        record = max(
            (item for item in records if item.status in allowed),
            key=lambda item: ((item.version or 0), (item.id or 0)),
            default=None,
        )
        if record is None:
            raise ServicePublicationConflictError("no actionable publication")
        return bot, record

    def _require_draft_lock(self, bot_id: str, owner_id: str, actor_id: str) -> None:
        info = self._lock_service.get_lock_info(bot_id, owner_id, actor_id)
        if not info.has_collaborators:
            return
        if info.lock is None or info.lock.holder_user_id != actor_id:
            raise ServicePublicationLockedError("edit lock required")

    def _operation(
        self,
        record: BotPublishRecord,
        *,
        action: str,
        result: Any,
        approval: Any = None,
    ) -> dict[str, Any]:
        approval_data = None
        if approval is not None:
            approval_data = {
                "required": approval.should_approval,
                "status": approval.status,
                "approval_id": (approval.approval or {}).get("puid"),
                "approval_url": (approval.approval or {}).get("approval_url"),
            }
        return {
            "bot_id": record.source_bot_id,
            "publication_id": record.id,
            "action": action,
            "accepted": True,
            "approval": approval_data,
            # The domain result may carry BaaS workflow ids, device ids and raw
            # upstream messages.  The public acknowledgement deliberately does
            # not serialize it; callers poll the publication projection instead.
            "operation_status": (
                "waiting_approval"
                if approval is not None and approval.should_approval
                else "pending"
            ),
        }

    async def advance(
        self,
        bot_id: str,
        stage: str,
        *,
        actor_id: str,
        owner_id: str,
        publish_mode: str | None = None,
    ) -> dict[str, Any]:
        if stage in {"staging", "prestable"}:
            bot, record = self._resolve_action_record(
                bot_id,
                PublishStatus.DRAFT,
                actor_id=actor_id,
                owner_id=owner_id,
            )
            self._require_draft_lock(bot_id, bot["owner_id"], actor_id)
            context = ServiceBotEvalContext(
                bot_id=str(bot["bot_id"]),
                bot_version=str(record.version),
                release_id=str(record.id),
                publish_id=str(record.id),
                operator_id=actor_id,
                latest_bot_modified_at=str(bot.get("gmt_modified") or ""),
            )
            gate_result = await self._eval_gate.precheck(
                context,
                trigger_source="draft_to_validate",
            )
            if gate_result.get("allowed") is not True:
                if gate_result.get("gate_status") == "PENDING":
                    raise ServicePublicationGatePendingError(gate_result)
                raise ServicePublicationGateBlockedError(gate_result)
            result = await self._flow_service.process(record.id, actor_id)
            return self._operation(
                record, action="publish_staging", result=result.model_dump()
            )
        if stage == "online":
            _, record = self._resolve_action_record(
                bot_id,
                PublishStatus.VALIDATING,
                actor_id=actor_id,
                owner_id=owner_id,
            )
            requested_mode = (
                publish_mode if publish_mode in {"auto", "manual"} else None
            )
            if requested_mode is not None:
                # Persist the explicit choice before the approval gate so a
                # non-owner approval resume (which may omit the field) keeps the
                # requested strategy instead of silently falling back to auto.
                self._publish_service.mutate_publish_ext(
                    record.id,
                    lambda ext: ext.__setitem__("publish_mode", requested_mode),
                )
                current = self._publish_service.get_publish_by_id(record.id)
                record = current or record
            ext = record.ext or {}
            stored_mode = str(ext.get("publish_mode") or "auto").lower()
            effective_mode = requested_mode or (
                stored_mode if stored_mode in {"auto", "manual"} else "auto"
            )
            approval = await self._approval_service.check_and_process_should_approval(
                record, actor_id
            )
            result: Any = None
            if not approval.should_approval:
                flow_result = await self._flow_service.process(
                    record.id, actor_id, publish_mode=effective_mode
                )
                result = flow_result.model_dump()
            return self._operation(
                record, action="publish_online", result=result, approval=approval
            )
        raise ServicePublicationConflictError("unsupported lifecycle stage")

    async def approve_publication(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Approve the current stage gate of a manual-mode online publication.

        Manual mode persists the BaaS publish workflow with
        ``auto_approve_publish=False``. The release then parks in BaaS
        ``APPROVING`` between stages; this operation forwards one explicit
        approval so BaaS continues with the next batch. The final approval is
        also handled here — BaaS closes the workflow to SUCCESS and the regular
        progress poll moves the publication to ``SUCCESS``.
        """
        _, record, _ = self._resolve_publication(
            bot_id,
            publication_id,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        if record.status != PublishStatus.ONLINE_PUB.value:
            raise ServicePublicationConflictError(
                "publication is not waiting for batch approval"
            )
        ext = record.ext or {}
        if str(ext.get("publish_mode") or "").lower() != "manual":
            raise ServicePublicationConflictError(
                "publication is not in manual publish mode"
            )
        restart_info = ext.get("restart", {}) or {}
        publish_info = ext.get("publish", {}) or {}
        baas_publish_id = (
            restart_info.get(PublishStage.ONLINE.value)
            or publish_info.get(PublishStage.ONLINE.value)
        )
        if not baas_publish_id:
            raise ServicePublicationConflictError(
                "no BaaS publish workflow for this publication"
            )
        # Bind the approval to the gate the user is actually looking at. A
        # duplicate/retried click after BaaS already moved past APPROVING must
        # not approve the next gate; the deterministic gate key also keeps the
        # BaaS request id stable for the same gate.
        progress = await asyncio.to_thread(
            self._flow_service.get_baas_publish_progress,
            baas_publish_id=int(baas_publish_id),
            include_devices=False,
        )
        if str(progress.get("status") or "").upper() != "APPROVING":
            raise ServicePublicationConflictError(
                "publication is not waiting for batch approval"
            )
        overall = progress.get("overall_progress") or {}
        gate_key = ":".join(
            str(part)
            for part in (
                publication_id,
                int(baas_publish_id),
                progress.get("current_stage") or "",
                overall.get("completed_batches") or 0,
            )
        )
        result = await asyncio.to_thread(
            self._flow_service.approve_baas_publish,
            baas_publish_id=int(baas_publish_id),
            operator=actor_id,
            gate_key=gate_key,
        )
        # The gate may have outlived the previous poll's 24h deadline. Re-arm a
        # fresh durable observer so this approved batch is driven to the next
        # gate (or to SUCCESS after the final batch) without a client.
        self._flow_service.rearm_progress_poll(publication_id)
        return self._operation(record, action="approve_publish", result=result)

    def restart(
        self,
        bot_id: str,
        stage: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        status = {
            "staging": PublishStatus.VALIDATING,
            "prestable": PublishStatus.VALIDATING,
            "online": PublishStatus.SUCCESS,
        }.get(stage)
        if status is None:
            raise ServicePublicationConflictError("unsupported lifecycle stage")
        _, record = self._resolve_action_record(
            bot_id,
            status,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        result = self._flow_service.restart_bot(record.id, actor_id)
        if not result.get("success"):
            raise ServicePublicationConflictError("restart is unavailable")
        acknowledgement = self._operation(record, action="restart_publish", result=result)
        if result.get("ext"):
            acknowledgement["ext"] = result["ext"]
        return acknowledgement

    def retry_failed_devices(
        self, bot_id: str, publication_id: int, *, actor_id: str,
        owner_id: str, max_manual_retries: int = 3,
    ) -> dict[str, Any]:
        """Retry the authorized publication's existing workflow, using the caller identity."""
        _, publication, _ = self._resolve_publication(
            bot_id, publication_id, actor_id=actor_id, owner_id=owner_id,
        )
        return self._flow_service.retry_failed_devices(
            publication.id, operator=actor_id, max_manual_retries=max_manual_retries,
        )

    def get_publish_progress(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Read-only BaaS publish progress for one publication.

        Stage is status-driven (``progress_stage_order``) so a verify-track
        publication can't read an online workflow and vice-versa. Within a stage
        ``ext["restart"][stage]`` wins over ``ext["publish"][stage]`` to track a
        restart in flight. No matching workflow id → 409.
        """
        _, publication, _ = self._resolve_publication(
            bot_id,
            publication_id,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        ext = publication.ext or {}
        restart_info = ext.get("restart", {}) or {}
        publish_info = ext.get("publish", {}) or {}
        baas_publish_id = None
        for stage in progress_stage_order(publication.status):
            baas_publish_id = restart_info.get(stage.value) or publish_info.get(stage.value)
            if baas_publish_id:
                break
        if not baas_publish_id:
            raise ServicePublicationConflictError(
                "no BaaS publish workflow for this publication"
            )
        progress = self._flow_service.get_baas_publish_progress(
            baas_publish_id=int(baas_publish_id),
            include_devices=True,
        )
        # The UI needs the strategy to decide whether an APPROVING gate is
        # actionable. Absence means the pre-existing all-auto behaviour.
        if isinstance(progress, dict):
            progress["publish_mode"] = str(
                (publication.ext or {}).get("publish_mode") or "auto"
            ).lower()
        return progress

    async def cancel_staging(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]:
        _, record = self._resolve_action_record(
            bot_id,
            PublishStatus.VALIDATING,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        result = await self._publish_service.offline_publish(record.id, operator_id=actor_id)
        return self._operation(record, action="cancel_staging", result=result)

    async def offline(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]:
        _, record = self._resolve_action_record(
            bot_id,
            PublishStatus.SUCCESS,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        approval = await self._approval_service.check_and_process_offline_approval(
            record, actor_id
        )
        result: Any = None
        if not approval.should_approval:
            result = await self._publish_service.offline_publish(record.id, operator_id=actor_id)
        return self._operation(
            record, action="offline", result=result, approval=approval
        )

    async def retry(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]:
        _, record = self._resolve_action_record(
            bot_id,
            PublishStatus.FAILED,
            actor_id=actor_id,
            owner_id=owner_id,
        )
        result = await self._flow_service.retry(record.id, actor_id)
        return self._operation(record, action="retry", result=result.model_dump())

    def reset_failed_to_draft(
        self, bot_id: str, version: int, *, actor_id: str, entity_id: str
    ) -> dict[str, Any]:
        """Reset exactly one entity/version through the existing status/ext CAS."""
        bot, level = self._resolve_bot(
            bot_id, actor_id=actor_id, owner_id=entity_id, entity_id=entity_id
        )
        record = self._publish_repo.get_by_source_bot_and_version(
            source_bot_pk=int(bot["id"]), version=version, env=get_current_env()
        )
        # COSEC: version is scoped to the authorized entity's immutable Bot PK.
        if (record is None or record.source_bot_pk != bot["id"]
                or record.source_bot_id != bot_id or record.env != get_current_env()):
            raise ServicePublicationNotFoundError("publication not found")
        if record.status != PublishStatus.FAILED.value:
            raise ServicePublicationConflictError("publication is not failed")
        self._require_draft_lock(bot_id, bot["entity_id"], actor_id)
        # 版本最新性守卫兜底：availableActions 只是指引，显式带旧 version 的
        # 直调仍会到达这里——非最新失败记录翻回草稿会产生被「新者胜」机制
        # 静默忽略的僵尸草稿，与 _actions 下发口径同源拒 409
        # （OpenSpec add-reset-draft-newer-version-guard，design D2）。
        records = self._publish_repo.list_by_source_bot(bot["id"], get_current_env())
        allowed, reason = can_reset_to_draft_from_records(record, records)
        if not allowed:
            raise ServicePublicationStaleVersionError(reason)
        expected_ext = copy.deepcopy(record.ext)
        ext = copy.deepcopy(record.ext or {})
        # 复位坑位:只清 publish/restart 中对应 stage(source_status=online_pub
        # → online,否则 verify)的引用,防再推进时进度查询读老发布id;binding 保留。
        stage = retreat_stage_for_status((record.ext or {}).get("source_status") or "")
        ext.get("publish", {}).pop(stage, None)
        ext.get("restart", {}).pop(stage, None)
        ext["source_status"] = ""
        try:
            updated = self._publish_service.update_publish_status_with_ext(
                publish_id=record.id, target_status=PublishStatus.DRAFT.value,
                source_status=PublishStatus.FAILED.value, ext=ext, expected_ext=expected_ext,
            )
        except PublishNotFoundError:
            raise ServicePublicationConflictError("publication changed") from None
        return self._project(updated, level=level, all_records=records)

    def delete_initial_draft(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> bool:
        _, record = self._resolve_action_record(
            bot_id,
            PublishStatus.DRAFT,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.OWNER,
        )
        if not self._publish_service.can_delete_bot(record.id):
            raise ServicePublicationConflictError("service bot cannot be deleted")
        deleted = bool(self._publish_service.delete_service_bot(record.id))
        if not deleted:
            raise ServicePublicationConflictError("service bot deletion failed")
        return True

    def _service_lock_info(
        self, bot: dict[str, Any], *, actor_id: str
    ) -> _ServiceEditLockInfo:
        info = self._lock_service.get_lock_info(
            bot["bot_id"], bot["owner_id"], actor_id
        )
        return _ServiceEditLockInfo(
            lock=info.lock,
            holder_name=info.holder_name,
            has_collaborators=info.has_collaborators,
            is_owner=info.is_owner,
            need_lock=info.has_collaborators,
        )

    def get_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> Any:
        bot, _ = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        return self._service_lock_info(bot, actor_id=actor_id)

    def _lockable_bot(self, bot: dict[str, Any], *, actor_id: str) -> bool:
        info = self._service_lock_info(bot, actor_id=actor_id)
        return info.has_collaborators

    def acquire_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> Any:
        bot, _ = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        if not self._lockable_bot(bot, actor_id=actor_id):
            return None
        return self._lock_service.acquire_lock(bot_id, bot["owner_id"], actor_id)

    def release_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> bool:
        bot, _ = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        return bool(
            self._lock_service.release_lock(bot_id, bot["owner_id"], actor_id, False)
        )

    def steal_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> Any:
        bot, _ = self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=owner_id,
            # COSEC: the lock service assumes authorization was already checked.
            # PD explicitly grants lock takeover to every Bot member, so prove
            # that relationship here before invoking the forceful operation.
            # ``Check(PermissionLevel.MEMBER)`` on the route says the same thing
            # for ``/openapi/v1`` callers and refuses first; this is the gate the
            # Service API contract promises to anyone else.
            required_level=PermissionLevel.MEMBER,
        )
        if not self._lockable_bot(bot, actor_id=actor_id):
            return None
        return self._lock_service.steal_lock(bot_id, bot["owner_id"], actor_id)
