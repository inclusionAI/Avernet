"""Stable HTTP schemas for the Todo Product Progress projection."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgress,
    TodoRolloutSummary,
    TodoStageProgress,
)

TodoProgressRuntimeKind = Literal[
    "product_collet", "product_runtime_pending", "legacy_context", "invalid_binding"
]
TodoProgressStageStatusSchema = Literal[
    "not_started",
    "in_progress",
    "pending_action",
    "reviewing",
    "interrupted",
    "completed",
    "cancelled",
    "unknown",
]


class TodoProgressStepResponse(BaseModel):
    """One persisted model summary rendered as a sub-step."""

    step_id: str = Field(description="Stable persisted projection identity.")
    name: str = Field(description="Concise step summary.")
    detail: str = Field(description="Bounded model-generated progress summary.")
    occurred_at: str | None = Field(
        default=None,
        description="Reliable message timestamp when the provider supplied one.",
    )


class TodoProgressOutputResponse(BaseModel):
    """Artifact reference; preview/download always uses the Todo Artifact API."""

    artifact_id: str | None = Field(
        default=None,
        description="Todo artifact identity when the runtime reference is resolvable.",
    )
    kind: str = Field(description="Runtime artifact kind.")
    name: str = Field(description="Human-readable artifact name.")
    summary: str = Field(description="Bounded artifact summary.")


class TodoProgressBlockerResponse(BaseModel):
    """Human-actionable blockage information."""

    reason: str | None = Field(default=None, description="Why the stage is blocked.")
    requested_action: str | None = Field(
        default=None,
        description="Action requested from the responsible Human.",
    )
    error_code: str | None = Field(
        default=None,
        description="Bounded runtime failure text when available.",
    )


class TodoStageProgressResponse(BaseModel):
    """Runtime projection for one stage fixed in the Todo snapshot."""

    stage_instance_id: str = Field(description="Stable Todo stage instance identity.")
    code: str = Field(description="Stable stage code matching the Product Profile.")
    name: str = Field(description="Human-readable stage name snapshot.")
    order: int = Field(description="Order fixed when the Todo was created.")
    kind: str = Field(description="Stage kind: bot or human.")
    status: TodoProgressStageStatusSchema = Field(description="Product stage state.")
    owner_user_id: str = Field(description="Responsible Human identity.")
    owner_user_name: str = Field(description="Responsible Human display name.")
    executor_subject_id: str = Field(description="Resolved executor identity.")
    executor_subject_name: str = Field(description="Resolved executor display name.")
    summary: str = Field(description="Deterministic stage summary.")
    current_step: str | None = Field(
        default=None,
        description="Latest normalized sub-step, when this stage's details were loaded.",
    )
    steps: list[TodoProgressStepResponse] = Field(
        default_factory=list,
        description="Persisted model-generated sub-steps in projection order.",
    )
    outputs: list[TodoProgressOutputResponse] = Field(
        default_factory=list,
        description="Artifact references produced by this stage.",
    )
    blocker: TodoProgressBlockerResponse | None = Field(
        default=None,
        description="Current blocker requiring Human action, if any.",
    )
    attempt_count: int = Field(description="Number of runtime attempts for this stage.")
    details_loaded: bool = Field(
        description="Whether the persisted sub-step projection was loaded."
    )
    messages_complete: bool | None = Field(
        default=None,
        description=(
            "Always null from Progress; this read does not query raw-message "
            "completion."
        ),
    )
    ignored_message_count: int = Field(
        description="Deprecated and always zero for the persisted Progress read."
    )
    updated_at: str | None = Field(
        default=None,
        description="Last reliable stage update timestamp.",
    )
    session_id: str | None = Field(
        default=None,
        description="Runtime session identity for the bound Bot execution.",
    )
    stage_rollout_id: int | None = Field(
        default=None,
        description=(
            "Producing Stage rollout identity. Clients use it to retain details "
            "loaded for the same stage rollout across newer progress snapshots."
        ),
    )
    review_required: bool = Field(
        default=False,
        description="Whether the configured Product stage requires Human review.",
    )
    review_stage_instance_id: str | None = Field(
        default=None,
        description="Hidden Todo Human stage to complete when approving this stage.",
    )

    @classmethod
    def from_record(cls, record: TodoStageProgress) -> "TodoStageProgressResponse":
        return cls(
            stage_instance_id=record.stage_instance_id,
            code=record.code,
            name=record.name,
            order=record.order,
            kind=record.kind,
            status=record.status.value,
            owner_user_id=record.owner_user_id,
            owner_user_name=record.owner_user_name,
            executor_subject_id=record.executor_subject_id,
            executor_subject_name=record.executor_subject_name,
            summary=record.summary,
            current_step=record.current_step,
            steps=[
                TodoProgressStepResponse(
                    step_id=step.step_id,
                    name=step.name,
                    detail=step.detail,
                    occurred_at=step.occurred_at,
                )
                for step in record.steps
            ],
            outputs=[
                TodoProgressOutputResponse(
                    artifact_id=output.artifact_id,
                    kind=output.kind,
                    name=output.name,
                    summary=output.summary,
                )
                for output in record.outputs
            ],
            blocker=(
                TodoProgressBlockerResponse(
                    reason=record.blocker.reason,
                    requested_action=record.blocker.requested_action,
                    error_code=record.blocker.error_code,
                )
                if record.blocker is not None
                else None
            ),
            attempt_count=record.attempt_count,
            details_loaded=record.details_loaded,
            messages_complete=record.messages_complete,
            ignored_message_count=record.ignored_message_count,
            updated_at=record.updated_at,
            stage_rollout_id=record.stage_rollout_id,
            session_id=record.session_id,
            review_required=record.review_required,
            review_stage_instance_id=record.review_stage_instance_id,
        )


class TodoRolloutSummaryResponse(BaseModel):
    """One plan/ColletRollout summary shown beside the stage timeline."""

    rollout_id: int = Field(description="ColletRollout identity.")
    ordinal: int = Field(description="Stable ordinal inside the Collet.")
    title: str = Field(description="Bounded plan title.")
    status: TodoProgressStageStatusSchema = Field(description="Rollout state.")
    is_focus: bool = Field(description="Whether this rollout is the runtime focus.")
    is_winner: bool = Field(description="Whether this rollout was selected as winner.")
    selected: bool = Field(description="Whether this summary is currently expanded.")
    plan_digest: str | None = Field(
        default=None, description="Frozen MultiRollout plan digest when available."
    )
    outputs: list[TodoProgressOutputResponse] = Field(
        default_factory=list,
        description="Bounded artifact references produced by this rollout.",
    )

    @classmethod
    def from_record(cls, record: TodoRolloutSummary) -> "TodoRolloutSummaryResponse":
        return cls(
            rollout_id=record.rollout_id,
            ordinal=record.ordinal,
            title=record.title,
            status=record.status.value,
            is_focus=record.is_focus,
            is_winner=record.is_winner,
            selected=record.selected,
            plan_digest=record.plan_digest,
            outputs=[
                TodoProgressOutputResponse(
                    artifact_id=output.artifact_id,
                    kind=output.kind,
                    name=output.name,
                    summary=output.summary,
                )
                for output in record.outputs
            ],
        )


class TodoProgressResponse(BaseModel):
    """Complete progress projection for one Product or Legacy Todo."""

    todo_id: str = Field(description="A-owned Todo identifier.")
    status: str = Field(description="Persisted Todo product state.")
    runtime_kind: TodoProgressRuntimeKind = Field(
        description="Authoritative Todo runtime mode."
    )
    runtime_unavailable: bool = Field(
        description="Whether Product runtime facts could not be read."
    )
    runtime_error_code: str | None = Field(
        default=None,
        description="Stable partial-data error, if any.",
    )
    current_stage_code: str | None = Field(
        default=None,
        description="Current actionable stage code, if any.",
    )
    rollout_revision: int | None = Field(
        default=None,
        description="Product rollout revision when runtime facts are available.",
    )
    stopped: bool | None = Field(
        default=None,
        description="Product runtime stopped fact when available.",
    )
    rollouts: list[TodoRolloutSummaryResponse] = Field(
        default_factory=list,
        description="All plan rollouts visible to the product, stable by ordinal.",
    )
    focus_rollout_id: int | None = Field(
        default=None,
        description="Current runtime focus rollout identity.",
    )
    selected_rollout_id: int | None = Field(
        default=None,
        description="Rollout whose stage details this response expands.",
    )
    stages: list[TodoStageProgressResponse] = Field(
        description="Product-owned stage skeleton with runtime state."
    )

    @classmethod
    def from_record(cls, record: TodoProgress) -> "TodoProgressResponse":
        return cls(
            todo_id=record.todo_id,
            status=record.status.value
            if isinstance(record.status, TodoStatus)
            else str(record.status),
            runtime_kind=(
                record.runtime_kind.value
                if hasattr(record.runtime_kind, "value")
                else record.runtime_kind
            ),
            runtime_unavailable=record.runtime_unavailable,
            runtime_error_code=record.runtime_error_code,
            current_stage_code=record.current_stage_code,
            rollout_revision=record.rollout_revision,
            stopped=record.stopped,
            rollouts=[
                TodoRolloutSummaryResponse.from_record(rollout)
                for rollout in record.rollouts
            ],
            focus_rollout_id=record.focus_rollout_id,
            selected_rollout_id=record.selected_rollout_id,
            stages=[
                TodoStageProgressResponse.from_record(stage) for stage in record.stages
            ],
        )
