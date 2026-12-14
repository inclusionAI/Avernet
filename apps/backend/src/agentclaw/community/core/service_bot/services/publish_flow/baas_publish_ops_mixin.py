"""Shared BaaS-layer publish ops, mixed in."""
from __future__ import annotations

from typing import Any, Dict

from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasPublishNotFoundError,
    BaasServiceError,
)
from agentclaw.community.core.service_bot.errors import (
    ServicePublishUpstreamError,
    ServicePublishWorkflowNotFoundError,
)
from agentclaw.community.log import get_logger

logger = get_logger()


class BaasPublishOpsMixin:
    """Shared BaaS-layer publish progress query, mixed in.

    Owns the BaaS publish-workflow progress query and the explicit batch-gate
    approval used by manual-mode online releases. Auto-mode releases still have
    no client-side approve step — every batch is approved server-side by BaaS.
    Creating the device binding and writing the publish record's ext/status are
    separate concerns (``DeviceBindingMixin`` / ``PublishExtMixin``).
    """

    def get_baas_publish_progress(
        self,
        *,
        baas_publish_id: int,
        include_devices: bool = True,
    ) -> Dict[str, Any]:
        """Query BaaS publish progress."""
        logger.info(
            f"[PublishFlowService.get_baas_publish_progress] Query BaaS progress: "
            f"baas_publish_id={baas_publish_id}, include_devices={include_devices}"
        )
        try:
            return self._baas_service.get_publish_progress(
                publish_id=int(baas_publish_id),
                include_devices=include_devices,
            )
        except BaasPublishNotFoundError as e:
            logger.error(
                f"[PublishFlowService.get_baas_publish_progress] "
                f"BaaS publish workflow not found: baas_publish_id={baas_publish_id}, "
                f"error={e}"
            )
            raise ServicePublishWorkflowNotFoundError(
                "publish workflow not found"
            ) from e
        except BaasServiceError as e:
            logger.error(
                f"[PublishFlowService.get_baas_publish_progress] "
                f"Failed to get BaaS publish progress: baas_publish_id={baas_publish_id}, "
                f"error={e}"
            )
            # Keep the BaaS failure class in the message: the static prefix alone
            # made the restart/scale sync log signatures (and the API result
            # message) a triage dead-end — a transport blip was indistinguishable
            # from a BaaS 5xx or a business rejection without log correlation.
            raise ServicePublishUpstreamError(f"publish provider failed: {e}") from e
        except Exception as e:
            logger.error(
                f"[PublishFlowService.get_baas_publish_progress] "
                f"Failed to get BaaS publish progress: baas_publish_id={baas_publish_id}, "
                f"error={e}"
            )
            raise

    def approve_baas_publish(
        self,
        *,
        baas_publish_id: int,
        operator: str,
        request_id: str,
        comment: str | None = None,
    ) -> Dict[str, Any]:
        """Approve the BaaS publish workflow's current stage gate.

        Only the manual-mode batch gate calls this; BaaS itself guards the state
        transition (APPROVING → ACTIVE) and returns an upstream error otherwise.
        """
        logger.info(
            "[PublishFlowService.approve_baas_publish] Approve stage gate: "
            "baas_publish_id=%s operator=%s", baas_publish_id, operator,
        )
        try:
            return self._baas_service.approve_publish(
                publish_id=int(baas_publish_id),
                operator=operator,
                request_id=request_id,
                comment=comment,
            )
        except BaasServiceError as e:
            logger.error(
                "[PublishFlowService.approve_baas_publish] "
                "BaaS approve failed: baas_publish_id=%s error=%s",
                baas_publish_id, e,
            )
            raise ServicePublishUpstreamError(f"publish provider failed: {e}") from e
