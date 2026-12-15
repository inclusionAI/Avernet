"""Shared BaaS-layer publish ops, mixed in."""
from __future__ import annotations

import hashlib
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

    Owns the BaaS publish-workflow progress query and the explicit stage-gate
    approval used by manual-mode online releases. Auto mode (#197) still
    auto-approves server-side and never calls the approve path. Creating the
    device binding and writing the publish record's ext/status are separate
    concerns (``DeviceBindingMixin`` / ``PublishExtMixin``).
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
        comment: str | None = None,
        gate_key: str | None = None,
    ) -> Dict[str, Any]:
        """Approve one manual-mode BaaS stage gate.

        Only the online release may opt into manual mode; the approval is a
        thin, authorized proxy to BaaS ``POST /publishes/{id}/approve``. BaaS
        owns the APPROVING -> ACTIVE transition and the final SUCCESS close, so
        this method deliberately does not mutate the publication record — the
        regular progress poll keeps observing the workflow.
        """
        logger.info(
            "[PublishFlowService.approve_baas_publish] Approving stage gate: "
            "baas_publish_id=%s operator=%s",
            baas_publish_id,
            operator,
        )
        try:
            request_key = gate_key or f"{baas_publish_id}:{operator}"
            return self._baas_service.approve_publish(
                publish_id=int(baas_publish_id),
                operator=operator,
                request_id=hashlib.sha256(
                    f"service-bot-approve:{request_key}".encode()
                ).hexdigest()[:32],
                comment=comment or "手动确认推进下一批",
            )
        except BaasServiceError as e:
            logger.error(
                "[PublishFlowService.approve_baas_publish] Failed: "
                "baas_publish_id=%s error=%s",
                baas_publish_id,
                e,
            )
            raise ServicePublishUpstreamError(
                f"publish provider failed: {e}"
            ) from e
