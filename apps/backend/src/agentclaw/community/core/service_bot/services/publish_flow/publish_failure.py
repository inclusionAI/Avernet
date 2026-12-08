"""Map provider diagnostics to fixed public messages; never return raw logs."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re

from pydantic import ValidationError

from agentclaw.community.core.service_bot.schemas.publish_failure import (
    PublishDeviceFailure, PublishFailure,
)
from agentclaw.community.core.service_bot.services.deploy.artifact_build_request import (
    ServiceArtifactBuildError,
)
from agentclaw.community.log import get_logger

logger = get_logger()
_MESSAGES = {
    "BACKUP_FAILED": "The pre-restart backup failed; the previous instance was not replaced.",
    "BUILD_FAILED": "Build failed; detailed cause is unavailable.",
    "DEPLOYMENT_FAILED": "Deployment failed; detailed cause is unavailable.",
    "HOOK_FAILED": "The instance startup hook failed.",
    "TIMEOUT": "The operation timed out; the detailed cause is unavailable.",
    "CONFIGURATION_INVALID": "The engine configuration is invalid or unsupported.",
    "FILE_SYNC_FAILED": "Publication file synchronization failed.",
    "PERMISSION_DENIED": "The operation was denied filesystem access.",
    "NOT_EXECUTED": "This instance was not processed because the publication failed earlier.",
    "SERVICE_ARTIFACT_LAYOUT_EVIDENCE_UNAVAILABLE": "The engine filesystem layout could not be obtained.",
    "SERVICE_ARTIFACT_LAYOUT_EVIDENCE_INVALID": "The engine filesystem layout is invalid.",
    "SERVICE_ARTIFACT_CENTER_STORE_NOT_READY": "A published skill is not ready for deployment.",
    "SERVICE_ARTIFACT_SNAPSHOT_INVALID": "The publication artifact snapshot is invalid.",
    "SERVICE_ARTIFACT_CLI_DELIVERY_IN_PROGRESS": "CLI installation or removal is in progress; wait for it to finish before rebuilding.",
    "SERVICE_ARTIFACT_CAPABILITY_CHANGED": "The engine deployment capability changed during the build.",
}


def _context(source_status: str, ext: dict, workflow_id: int | str | None) -> dict:
    stage = ("online" if source_status in {"online_pub", "success"} else
             "verify" if source_status in {"building", "built", "validate_pub", "validating"} else "unknown")
    restart_id = (ext.get("restart") or {}).get(stage)
    restart = source_status in {"success", "validating"} or (
        workflow_id is not None and restart_id is not None and str(restart_id) == str(workflow_id)
    )
    return {
        "step": "build" if source_status == "building" else "deploy",
        "action": "restart_publish" if restart else ("publish_online" if stage == "online" else "publish_staging"),
        "stage": stage,
        "workflow_id": str(workflow_id) if workflow_id is not None else None,
        "occurred_at": datetime.now(timezone.utc),
    }


def _category(text: str, default: str) -> str:
    lowered = text.lower()
    for markers, code in [
        (("before this record could be processed", "not executed", "not processed"), "NOT_EXECUTED"),
        (("timed out", "timeout"), "TIMEOUT"),
        (("invalid config", "configuration is invalid", "unrecognized key", "unsupported config"), "CONFIGURATION_INVALID"),
        (("permission denied", "operation not permitted"), "PERMISSION_DENIED"),
        (("rsync", "file synchronization failed"), "FILE_SYNC_FAILED"),
    ]:
        if any(marker in lowered for marker in markers):
            return code
    return default


def from_exception(error: Exception, source_status: str, ext: dict) -> PublishFailure:
    """Classify an already-caught error without exposing its text."""
    default = "BUILD_FAILED" if source_status == "building" else "DEPLOYMENT_FAILED"
    code = error.code.value if isinstance(error, ServiceArtifactBuildError) else _category(str(error), default)
    if code not in _MESSAGES:
        code = default
    return PublishFailure(code=code, message=_MESSAGES[code], **_context(source_status, ext, None))


def from_progress(progress: dict, source_status: str, ext: dict, workflow_id: int | str) -> PublishFailure:
    """Extract bounded instance facts from existing BaaS progress."""
    raw_devices = progress.get("failed_devices") or []
    if not isinstance(raw_devices, list):
        raw_devices = []
    devices = []
    for raw in raw_devices[:20]:
        if not isinstance(raw, dict):
            raw = {}
        message = raw.get("result_message")
        payload = {}
        if isinstance(message, str) and message.startswith("{"):
            try:
                value = json.loads(message)
                if isinstance(value, dict):
                    payload = value
            except (ValueError, TypeError):
                pass
        text = " ".join(str(payload.get(key) or "") for key in ("message", "stderr", "stdout")) if payload else str(message or "")
        exit_code = payload.get("exit_code")
        confirmed_exit = type(exit_code) is int and exit_code >= 0
        code = _category(text, "HOOK_FAILED" if confirmed_exit else "DEPLOYMENT_FAILED")
        execution = "not_executed" if code == "NOT_EXECUTED" else ("executed" if confirmed_exit else "unknown")
        identifier = raw.get("device_uuid")
        if not isinstance(identifier, str) or not re.fullmatch(r"DEVICE-[A-Za-z0-9_-]{1,100}", identifier):
            device_id = raw.get("device_id")
            identifier = str(device_id) if type(device_id) is int and device_id > 0 else "unknown"
        devices.append(PublishDeviceFailure(
            instance_id=identifier, code=code, message=_MESSAGES[code], execution=execution,
            exit_code=exit_code if confirmed_exit and execution == "executed" else None,
        ))
    primary = next((d.code for d in devices if d.execution != "not_executed"), "DEPLOYMENT_FAILED")
    return PublishFailure(
        code=primary, message=_MESSAGES[primary], failed_count=len(raw_devices), devices=devices,
        **_context(source_status, ext, workflow_id),
    )


def project_failure(record) -> PublishFailure | None:
    """Read a current snapshot only; historical raw error messages stay private."""
    ext = record.ext or {}
    restart = ext.get("restart") or {}
    # Engine-owned preflight failures preserve the previously serving version.
    operation_id = restart.get("operation_id")
    if record.status in {"success", "validating"} and restart.get("engine") in {"aicoding", "claude_code"} and restart.get("status") == "FAILED" and isinstance(operation_id, str) and re.fullmatch(r"[0-9a-f]{32}", operation_id):
        failure = from_exception(RuntimeError(), record.status, ext)
        if restart.get("failure_phase", restart.get("phase")) == "BACKING_UP":
            failure.code = "BACKUP_FAILED"
            failure.message = _MESSAGES[failure.code]
        failure.operation_id = operation_id
        failure.occurred_at = record.gmt_modified
        return failure
    if record.status != "failed":
        return None
    snapshot = ext.get("failure")
    if isinstance(snapshot, dict):
        try:
            failure = PublishFailure.model_validate(snapshot)
            key = "restart" if failure.action == "restart_publish" else "publish"
            current_id = (ext.get(key) or {}).get(failure.stage)
            context = _context(ext.get("source_status", ""), ext, failure.workflow_id)
            matches = failure.action == context["action"] and failure.stage == context["stage"]
            if matches and (failure.workflow_id is None or (current_id is not None and str(current_id) == failure.workflow_id)):
                failure.message = _MESSAGES[failure.code]
                for device in failure.devices:
                    device.message = _MESSAGES[device.code]
                return failure
        except ValidationError:
            logger.warning("publish.failure.invalid_snapshot publication_id=%s", getattr(record, "id", None))
    source_status = ext.get("source_status", "")
    failure = from_exception(RuntimeError(), source_status, ext)
    failure.occurred_at = record.gmt_modified
    return failure
