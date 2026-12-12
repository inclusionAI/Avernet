"""Service-Bot scale OpenAPI orchestration mixin for ``ServicePublicationFacade``.

Extracted from ``service_publication_facade`` to keep every module under the
1000-line cap (Rule 9). All preflight validations — Bot addressing, ADMIN
authorization, live ``SUCCESS`` online publication, provider scale capability,
online binding presence, and fail-closed allowlist/CPU capacity policy — run
before any write to ``bot.ext``. When ``PublishFlowService.scale_bot`` fails,
``service_bot_config.device_count`` is restored on a best-effort basis without
clobbering concurrent changes to sibling keys.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.service_bot.errors import (
    ServiceBotScaleNotAllowedError,
    ServicePublicationConflictError,
    ServicePublicationUnsupportedError,
    ServicePublishUpstreamError,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError
from agentclaw.community.core.service_bot.services.publish_exceptions import (
    PublishNotFoundError,
    PublishStatusInvalidError,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.services.scale_capacity_policy import (
    ScaleCapacityPolicy,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

if TYPE_CHECKING:
    from agentclaw.community.core.bot_management.services.bot_service import BotService
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.identity import (
        UserListRepositoryProtocol,
    )
    from agentclaw.community.core.repository.protocols.publishing import (
        BotPublishRepositoryProtocol,
    )
    from agentclaw.community.core.service_bot.services.bot_publish_service import (
        BotPublishService,
    )
    from agentclaw.community.core.service_bot.services.publish_flow_service import (
        PublishFlowService,
    )

logger = get_logger()

_CONFLICT_ERROR_MARKERS = (
    "target count equals current count",
    "no scaling needed",
    "already scaling",
    "in progress",
    "in-flight",
    "in flight",
    "destroying",
    "conflict",
)


def _is_scale_conflict_error(exc: Exception) -> bool:
    if isinstance(exc, (PublishNotFoundError, PublishStatusInvalidError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else None
        if status == 409:
            return True
        if status == 400 and exc.response is not None:
            body = (exc.response.text or "").lower()
            return any(marker in body for marker in _CONFLICT_ERROR_MARKERS)
        return False
    if isinstance(exc, (BaasServiceError, PublishFlowServiceError)):
        text = str(exc).lower()
        return any(marker in text for marker in _CONFLICT_ERROR_MARKERS)
    return False


class ServicePublicationFacadeScaleMixin:
    """Service-Bot online instance scaling orchestration, mixed into the facade."""

    _bot_repo: "BotRepository"
    _publish_repo: "BotPublishRepositoryProtocol"
    _publish_service: "BotPublishService"
    _flow_service: "PublishFlowService"
    _bot_service: "BotService"
    _user_list_repo: "UserListRepositoryProtocol | None"

    def _resolve_bot(  # type: ignore[empty-body]
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
        required_level: PermissionLevel = PermissionLevel.MEMBER,
        require_service: bool = True,
        entity_id: str | None = None,
    ) -> tuple[dict[str, Any], PermissionLevel]: ...

    @staticmethod
    def _service_config(bot: dict[str, Any]) -> dict[str, Any]: ...  # type: ignore[empty-body]

    def _assert_scale_supported(self, bot: dict[str, Any]) -> None:
        behavior = self._flow_service.provider_behavior(bot)
        if not bool(getattr(behavior, "supports_scale", False)):
            raise ServicePublicationUnsupportedError(
                "service bot engine does not support scaling"
            )

    def _compensate_device_count(
        self,
        *,
        bot: dict[str, Any],
        had_previous: bool,
        previous_value: Any,
    ) -> None:
        bot_id = str(bot["bot_id"])
        owner_id = str(bot["owner_id"])
        entity_id = str(bot["entity_id"])
        try:
            latest_bot = self._bot_repo.get_by_id_and_entity(bot_id, entity_id) or bot
            latest_sbc = dict(self._service_config(latest_bot))
            if had_previous:
                latest_sbc["device_count"] = previous_value
            else:
                latest_sbc.pop("device_count", None)
            self._bot_service.update_bot_ext(
                bot_id,
                owner_id,
                {"service_bot_config": latest_sbc},
            )
            logger.info(
                "service_publication.scale.compensated bot_id=%s entity_id=%s "
                "had_previous=%s restored_device_count=%s",
                bot_id,
                entity_id,
                had_previous,
                previous_value if had_previous else None,
            )
        except Exception as comp_exc:
            logger.error(
                "service_publication.scale.compensate_failed bot_id=%s entity_id=%s "
                "had_previous=%s error_type=%s",
                bot_id,
                entity_id,
                had_previous,
                type(comp_exc).__name__,
            )

    async def scale_service_bot(
        self,
        bot_id: str,
        count: int,
        *,
        actor_id: str,
        entity_id: str,
    ) -> dict[str, Any]:
        """Scale a live online service Bot after fail-closed allowlist/CPU checks."""
        bot, _ = self._resolve_bot(
            bot_id,
            actor_id=actor_id,
            owner_id=entity_id,
            required_level=PermissionLevel.ADMIN,
            require_service=True,
            entity_id=entity_id,
        )
        env = get_current_env()
        records = self._publish_repo.list_by_source_bot(int(bot["id"]), env)
        record = max(
            (
                item
                for item in records
                if item.status == PublishStatus.SUCCESS.value
            ),
            key=lambda item: ((item.version or 0), (item.id or 0)),
            default=None,
        )
        if record is None:
            raise ServicePublicationConflictError(
                "service bot has no live online publication"
            )

        self._assert_scale_supported(bot)

        online_binding_id = ((record.ext or {}).get("binding") or {}).get(
            PublishStage.ONLINE.value
        )
        if not online_binding_id:
            raise ServicePublicationConflictError(
                "online publication has no active device binding"
            )
        binding = self._publish_service.get_device_binding_by_id(online_binding_id)
        if binding is None or not binding.device_id:
            raise ServicePublicationConflictError(
                "online device binding is missing bot_uuid"
            )
        bot_uuid = str(binding.device_id)

        if self._user_list_repo is None:
            raise ServiceBotScaleNotAllowedError(
                "Scale allowlist repository is not configured",
                reason="repository_not_configured",
            )
        decision = ScaleCapacityPolicy(self._user_list_repo).evaluate(
            bot=bot,
            target_count=count,
            env=env,
        )

        # Preserve every sibling field in service_bot_config (cpu, memory, disk,
        # should_approval) when updating device_count.
        current_sbc = dict(self._service_config(bot))
        had_previous_device_count = "device_count" in current_sbc
        previous_device_count = current_sbc.get("device_count")
        updated_device_count = (
            not had_previous_device_count
            or isinstance(previous_device_count, bool)
            or previous_device_count != count
        )
        if updated_device_count:
            self._bot_service.update_bot_ext(
                str(bot["bot_id"]),
                str(bot["owner_id"]),
                {"service_bot_config": {**current_sbc, "device_count": count}},
            )

        try:
            scale_result = await self._flow_service.scale_bot(
                publish_id=record.id,
                operator=actor_id,
            )
        except Exception as exc:
            logger.warning(
                "service_publication.scale.flow_failed bot_id=%s entity_id=%s "
                "publication_id=%s error_type=%s",
                bot["bot_id"],
                bot["entity_id"],
                record.id,
                type(exc).__name__,
            )
            if updated_device_count:
                self._compensate_device_count(
                    bot=bot,
                    had_previous=had_previous_device_count,
                    previous_value=previous_device_count,
                )
            if _is_scale_conflict_error(exc):
                raise ServicePublicationConflictError(
                    "service bot cannot be scaled in its current state"
                ) from None
            raise ServicePublishUpstreamError(
                "service bot scale submission failed"
            ) from None

        baas_publish_id = (
            scale_result.get("baas_publish_id")
            if isinstance(scale_result, dict)
            else None
        )
        if baas_publish_id is None and isinstance(scale_result, dict):
            nested = scale_result.get("data")
            if isinstance(nested, dict):
                baas_publish_id = nested.get("publish_id")
        if baas_publish_id is None:
            if updated_device_count:
                self._compensate_device_count(
                    bot=bot,
                    had_previous=had_previous_device_count,
                    previous_value=previous_device_count,
                )
            raise ServicePublishUpstreamError(
                "service bot scale did not return a BaaS publish workflow id"
            )

        return {
            "bot_id": str(bot["bot_id"]),
            "entity_id": str(bot["entity_id"]),
            "publication_id": int(record.id),
            "bot_uuid": str(scale_result.get("bot_uuid") or bot_uuid),
            "target_count": decision.target_count,
            "per_instance_cpu": decision.per_instance_cpu,
            "cpu_source": decision.cpu_source,
            "required_cpu": decision.required_cpu,
            "capacity_cpu": decision.capacity_cpu,
            "baas_publish_id": int(baas_publish_id),
            "accepted": True,
        }


__all__ = ["ServicePublicationFacadeScaleMixin"]
