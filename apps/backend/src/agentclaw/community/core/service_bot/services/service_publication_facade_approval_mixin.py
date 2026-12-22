"""Batch-approval and progress OpenAPI seam for the service publication facade.

Extracted from ``service_publication_facade`` to respect the 1000-line module cap
(Rule 9). Manual online publish parks in BaaS ``APPROVING`` between batches; these
two methods resolve+authorize the publication, forward one explicit approval (with
a stable per-gate key) and expose the read-only BaaS progress the UI polls.

The host facade supplies ``_resolve_publication``, ``_flow_service`` and
``_operation`` (same names the main class already uses), so this mixin carries no
constructor of its own.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agentclaw.community.core.service_bot.errors import (
    ServicePublicationConflictError,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.publish_flow.stage_status_mixin import (
    progress_stage_order,
)
from agentclaw.community.core.service_bot.types import PublishStage

if TYPE_CHECKING:
    from agentclaw.community.core.service_bot.services.publish_flow_service import (
        PublishFlowService,
    )


class ServicePublicationFacadeApprovalMixin:
    """Manual-mode batch approval plus status-driven progress projection."""

    _flow_service: "PublishFlowService"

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

