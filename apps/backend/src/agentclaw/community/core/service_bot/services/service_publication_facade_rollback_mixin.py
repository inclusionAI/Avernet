"""Rollback OpenAPI seam for the service publication facade.

Extracted from ``service_publication_facade`` to respect the 1000-line module cap
(Rule 9). These two methods are the thin OpenAPI layer over the already-implemented
domain rollback in ``PublishRollbackMixin`` / ``rollback_ops_mixin``; they add no
new domain behaviour, only resolve+authorize+project.

The host facade supplies ``_resolve_publication``, ``_publish_service`` and
``_publish_repo`` (same names the main class already uses), so this mixin carries
no constructor of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.service_bot.errors import (
    ServiceContainerUpstreamError,
    ServicePublicationConflictError,
    ServicePublicationRollbackConflictError,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.publish_exceptions import (
    BotPublishServiceError,
    PublishNotFoundError,
    PublishStatusInvalidError,
)
from agentclaw.community.core.service_bot.services.publish_flow_service import (
    PublishFlowServiceError,
)

if TYPE_CHECKING:
    from agentclaw.community.core.repository.protocols.publishing import (
        BotPublishRepositoryProtocol,
    )
    from agentclaw.community.core.service_bot.services.bot_publish_service import (
        BotPublishService,
    )


class ServicePublicationFacadeRollbackMixin:
    """Success-regret rollback OpenAPI seam, mixed into the facade.

    Host class must provide ``_resolve_publication``, ``_publish_service`` (a
    ``BotPublishService`` exposing ``can_rollback`` / ``rollback_publish`` via
    ``PublishRollbackMixin``) and ``_publish_repo`` (``BotPublishRepositoryProtocol``).
    """

    _publish_repo: "BotPublishRepositoryProtocol"
    _publish_service: "BotPublishService"

    def _resolve_publication(  # type: ignore[empty-body]
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
        required_level: PermissionLevel = PermissionLevel.MEMBER,
    ): ...

    def can_rollback(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Read-only rollback eligibility for a SUCCESS or FAILED publication (ADMIN-gated).

        Delegates to domain ``PublishRollbackMixin.can_rollback``'s conditions
        (SUCCESS / online-gray FAILED / has predecessor / no rollback_restored_from
        marker / version chain not extended / paired target status / target has
        build artifact). Other states return the domain reason and never surface
        the rollback action.
        """
        _, record, _ = self._resolve_publication(
            bot_id,
            publication_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.ADMIN,
        )
        can, reason = self._publish_service.can_rollback(record.id)
        result: dict[str, Any] = {"can_rollback": can}
        if not can:
            result["reason"] = reason
            return result
        # Surface the rollback target so the confirm dialog can name it without
        # a second round-trip. The predecessor is the last_pub_id record.
        if record.last_pub_id:
            target = self._publish_repo.get_by_id(record.last_pub_id)
            if target is not None:
                result["target_publish_id"] = target.id
                result["target_version"] = target.version
        return result

    async def rollback_publish(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Roll a SUCCESS or FAILED publication back to the previous formal version (ADMIN-gated).

        Thin openapi seam over the already-implemented domain
        ``PublishRollbackMixin.rollback_publish``: require-employee-approval gate,
        atomic ``rollback_flip`` — the restored side's shape follows whether the
        predecessor was displaced (previous UPGRADED→SUCCESS with anti-chain
        marker: 成功回滚 / 重启失败回滚; or previous SUCCESS kept, asymmetric
        no-op: 灰度在线失败回滚), ``execute_rollback``
        re-deploys the target version's artifact (BaaS destroy+create rebuilds the
        destroyed gray-failure sandbox) and enqueues progress poll (ONLINE_PUB→SUCCESS).
        """
        _, record, _ = self._resolve_publication(
            bot_id,
            publication_id,
            actor_id=actor_id,
            owner_id=owner_id,
            required_level=PermissionLevel.ADMIN,
        )
        # SUCCESS(反悔回滚)与 FAILED(灰度在线失败/发布后重启失败回滚)均透传给
        # domain can_rollback 条件组裁决;verify 失败(source_status=BUILT)等
        # 不可回滚态由 domain 挡下(BotPublishServiceError),seam 不重复过滤。
        if record.status not in (
            PublishStatus.SUCCESS.value,
            PublishStatus.FAILED.value,
        ):
            raise ServicePublicationRollbackConflictError(
                "publication cannot be rolled back "
                f"(only SUCCESS or FAILED; current: {record.status})"
            )
        try:
            return await self._publish_service.rollback_publish(
                publish_id=record.id,
                operator=actor_id,
            )
        except (PublishNotFoundError, PublishStatusInvalidError) as exc:
            # State raced between the projection check and the domain write; expose
            # it as the same stable state conflict used by upgrade.
            raise ServicePublicationConflictError(
                "publication cannot be rolled back"
            ) from exc
        except BotPublishServiceError as exc:
            # can_rollback refused (the same controlled reason the can-rollback
            # read endpoint reports) or the atomic rollback_flip itself failed.
            # The rollback router passes the controlled reason through to the
            # public envelope instead of the generic conflict fixed message.
            raise ServicePublicationRollbackConflictError(
                f"publication cannot be rolled back: {exc}"
            ) from exc
        except PublishFlowServiceError as exc:
            # execute_rollback could not submit the re-deploy (missing artifact /
            # binding). Surface as the same upstream envelope used by upgrade.
            raise ServiceContainerUpstreamError(
                "rollback deploy submission failed"
            ) from exc
