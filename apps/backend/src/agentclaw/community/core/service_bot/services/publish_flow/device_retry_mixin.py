"""Retry failed devices without creating a new release or restart workflow."""
from __future__ import annotations

import copy
import time

from agentclaw.community.core.service_bot.repository.models import PublishOperationKind, PublishStatus
from agentclaw.community.core.service_bot.services.bot_publish_service import PublishNotFoundError
from agentclaw.community.core.service_bot.services.publish_flow.errors import PublishFlowServiceError
from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
    enqueue_progress_poll, enqueue_restart_poll,
)
from agentclaw.community.log import get_logger

logger = get_logger()
_DEVICE_RETRY_HORIZON_SECONDS = 86400


class DeviceRetryMixin:
    """Own the workflow target, CAS recovery, and bounded device retry window."""

    def retry_failed_devices(
        self, publish_id: int, *, operator: str, max_manual_retries: int = 3,
    ) -> dict:
        record = self.get_publish_record(publish_id)
        if record is None:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")
        if record.status != PublishStatus.FAILED.value:
            raise PublishFlowServiceError("Only failed publications support failed-device retry")
        ext = copy.deepcopy(record.ext or {})
        expected_ext = copy.deepcopy(ext)
        try:
            source = PublishStatus(ext.get("source_status"))
        except ValueError as exc:
            raise PublishFlowServiceError("Missing or unsupported pre-failure status") from exc
        stage = self._determine_restart_stage(source)
        if stage is None:
            raise PublishFlowServiceError("Failure has no retryable device workflow")
        workflow, restart = self._device_retry_target(publish_id, ext, source, stage.value)
        # Identity and workflow selection are fixed before the single side-effecting POST.
        result = self._baas_service.retry_failed_publish_devices(
            workflow, operator=operator, max_manual_retries=max_manual_retries,
        )
        output = {**result, "publication_id": publish_id, "baas_publish_id": workflow,
                  "coordination_status": "not_required"}
        if not result["accepted_count"]:
            return output
        ext.pop("retry", None)
        ext.pop("error_message", None)
        ext["device_retry"] = {
            "baas_publish_id": workflow, "stage": stage.value, "restart": restart,
            "accepted": result["accepted"],
            "deadline_at": time.time() + _DEVICE_RETRY_HORIZON_SECONDS,
        }
        if restart:
            ext["retry"] = True
            ext.setdefault("restart", {}).update({stage.value: workflow, "restarting": True})
        try:
            self._update_publish_status(
                publish_id=publish_id, target_status=source, source_status=PublishStatus.FAILED,
                ext=ext, expected_ext=expected_ext, audit_operator_id=operator,
            )
            enqueue = enqueue_restart_poll if restart else enqueue_progress_poll
            enqueue(self._task_queue_service, publish_id=publish_id)
        except Exception as exc:
            # Accepted is irreversible here. Report it explicitly; never submit another POST.
            output["coordination_status"] = "failed"
            logger.warning(
                "service_bot.device_retry.reconcile publication_id=%s baas_publish_id=%s "
                "result=failed error_type=%s accepted=%s",
                publish_id, workflow, type(exc).__name__, result["accepted"],
            )
            return output
        output["coordination_status"] = "pending"
        logger.info(
            "service_bot.device_retry.reconcile publication_id=%s baas_publish_id=%s "
            "stage=%s restart=%s result=pending accepted=%s",
            publish_id, workflow, stage.value, restart, result["accepted"],
        )
        return output

    def _device_retry_target(self, publish_id: int, ext: dict, source: PublishStatus, stage: str):
        release_id = (ext.get("publish") or {}).get(stage)
        restart_id = (ext.get("restart") or {}).get(stage)
        restart_op = self._publish_operation_repo.get_latest_by_kind(
            publish_id, PublishOperationKind.RESTART.value, stage,
        )
        if restart_op is not None and restart_op.baas_publish_id is not None:
            restart_id = restart_op.baas_publish_id
        stable = source in (PublishStatus.VALIDATING, PublishStatus.SUCCESS)
        # A historical restart must not shadow a later failed release. Workflow IDs
        # are monotonic; stable states, unlike *_PUB, can only fail from restart sync.
        restart = stable or bool(restart_id and (not release_id or int(restart_id) > int(release_id)))
        workflow = restart_id if restart else release_id
        if not workflow or (not restart and source not in (PublishStatus.VALIDATE_PUB, PublishStatus.ONLINE_PUB)):
            raise PublishFlowServiceError("Failed publication has no identifiable device workflow")
        return int(workflow), restart

    def _device_retry_progress(self, publish_id: int, workflow: int, ext: dict, progress: dict) -> dict:
        """Interpret FAILED only while this accepted attempt still has devices in flight."""
        marker = ext.get("device_retry") or {}
        if marker.get("baas_publish_id") != int(workflow):
            return progress
        if progress.get("status") == "SUCCESS":
            self._publish_operation_repo.recover_by_workflow(publish_id, int(workflow))
            return progress
        if time.time() >= marker["deadline_at"]:
            return {**progress, "status": "FAILED"}
        if progress.get("status") != "FAILED":
            return progress
        devices = [device for batch in progress.get("device_details", [])
                   for device in batch.get("devices", [])]
        waiting = any(
            device.get("device_uuid") == accepted["device_uuid"]
            and device.get("publish_manual_retry_count") == accepted["publish_manual_retry_count"]
            and device.get("result_status") == "PROCESSING"
            for accepted in marker["accepted"] for device in devices
        )
        if waiting:
            logger.info(
                "service_bot.device_retry.wait publication_id=%s baas_publish_id=%s deadline_at=%s",
                publish_id, workflow, marker["deadline_at"],
            )
            return {**progress, "status": "PROCESSING"}
        return progress
