"""Safe, publication-owned failure summaries shared by lifecycle responses."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

FailureCode = Literal[
    "BACKUP_FAILED", "BUILD_FAILED", "DEPLOYMENT_FAILED", "HOOK_FAILED", "TIMEOUT",
    "CONFIGURATION_INVALID", "FILE_SYNC_FAILED", "PERMISSION_DENIED", "NOT_EXECUTED",
    "SERVICE_ARTIFACT_LAYOUT_EVIDENCE_UNAVAILABLE", "SERVICE_ARTIFACT_LAYOUT_EVIDENCE_INVALID",
    "SERVICE_ARTIFACT_CENTER_STORE_NOT_READY", "SERVICE_ARTIFACT_SNAPSHOT_INVALID",
    "SERVICE_ARTIFACT_CAPABILITY_CHANGED", "SERVICE_ARTIFACT_CLI_DELIVERY_IN_PROGRESS",
]


class PublishDeviceFailure(BaseModel):
    """Safe outcome for one instance in a failed publication operation."""

    instance_id: str = Field(description="Instance identifier, or unknown when unavailable.")
    code: FailureCode = Field(description="Stable category of the instance operation failure.")
    message: str = Field(description="Safe explanation of the instance outcome; excludes raw logs.")
    execution: Literal["executed", "not_executed", "unknown"] = Field(
        description="Whether execution is confirmed, was skipped after an earlier failure, or is unknown."
    )
    exit_code: int | None = Field(
        default=None, description="Confirmed nonnegative script exit code; null for synthetic or unknown exits."
    )


class PublishFailure(BaseModel):
    """Bounded safe failure summary for the current publication operation."""

    code: FailureCode = Field(description="Stable failure category; unknown causes use contextual failure guidance.")
    message: str = Field(description="Safe user-facing explanation without raw exception or provider output.")
    step: Literal["build", "deploy", "start", "unknown"] = Field(
        description="Known operation step associated with the failure, or unknown."
    )
    action: Literal["publish_staging", "publish_online", "restart_publish"] = Field(
        description="Publication or restart action whose current operation failed."
    )
    stage: Literal["verify", "online", "unknown"] = Field(
        description="Verification or online environment selected for the failed operation, or unknown."
    )
    occurred_at: datetime = Field(description="Time the failure was observed; not necessarily the script failure time.")
    workflow_id: str | None = Field(
        default=None, description="Associated deployment workflow identifier, or null before issuance or when unknown."
    )
    operation_id: str | None = Field(
        default=None, description="Existing operation identity when available; null when no operation identity is known."
    )
    failed_count: int = Field(
        default=0, ge=0, description="Total failed workflow records, including records explicitly never executed."
    )
    devices: list[PublishDeviceFailure] = Field(
        default_factory=list, max_length=20,
        description="At most twenty safe instance outcomes; failed_count retains the uncapped total."
    )
