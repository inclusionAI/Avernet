"""HTTP request and response schemas for the Todo workbench."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentclaw.community.adapters.http.openapi_v1.enums import _DocumentedEnum
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportProcessResult,
)
from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactKind,
    TodoArtifactRecord,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACCEPTANCE_ID_LENGTH,
    MAX_ACCEPTANCE_TARGETS,
    MAX_ACTOR_ID_LENGTH,
    MAX_ACTOR_NAME_LENGTH,
    MAX_ARTIFACT_ID_LENGTH,
    MAX_BOT_ID_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_EVENT_ID_LENGTH,
    MAX_INTERACTION_MENTIONS,
    MAX_MESSAGE_LENGTH,
    MAX_TITLE_LENGTH,
    TodoEventRecord,
    TodoRecord,
)
from agentclaw.community.core.task.todos.import_models import (
    TodoImportAuditRecord,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoProductColletStatus,
)
from agentclaw.community.core.task.todos.product_state_sync_models import (
    TodoProductStateSyncResult,
)
from agentclaw.community.core.task.todos.source_models import (
    MAX_TODO_SOURCE_CONTAINER_ID_LENGTH,
    MAX_TODO_SOURCE_ITEM_ID_LENGTH,
    MAX_TODO_SOURCE_OWNER_ID_LENGTH,
    MAX_TODO_SOURCE_OWNER_NAME_LENGTH,
    MAX_TODO_SOURCE_PRIORITY_LENGTH,
    MAX_TODO_SOURCE_STATUS_LENGTH,
    MAX_TODO_SOURCE_TIMESTAMP_LENGTH,
    MAX_TODO_SOURCE_UPDATED_AT_LENGTH,
    MAX_TODO_SOURCE_URL_LENGTH,
    TodoSourceDraft,
    TodoSourceProject,
    TodoSourceWorkItem,
    normalize_todo_source_metadata,
)
from agentclaw.community.core.task.todos.stage_models import TodoStageRecord

from .auto_import_schemas import (
    CreateTodoAutoImportRuleRequest as CreateTodoAutoImportRuleRequest,
    TodoAutoImportCheckpointRequest as TodoAutoImportCheckpointRequest,
    TodoAutoImportProgressResponse as TodoAutoImportProgressResponse,
    TodoAutoImportRuleResponse as TodoAutoImportRuleResponse,
    UpdateTodoAutoImportRuleRequest as UpdateTodoAutoImportRuleRequest,
)


class TodoSourceProjectResponse(BaseModel):
    """One Dima workspace or project visible to the authenticated Human."""

    id: str = Field(description="Stable Dima workspace or project identifier.")
    name: str = Field(description="Human-readable Dima workspace or project name.")
    kind: Literal["workspace", "project"] = Field(
        description="Whether this selectable container is a workspace or project."
    )

    @classmethod
    def from_record(cls, record: TodoSourceProject) -> "TodoSourceProjectResponse":
        return cls(id=record.id, name=record.name, kind=record.kind)


class TodoSourceWorkItemResponse(BaseModel):
    """One normalized Dima Req, Task, or Bug selectable for import."""

    id: str = Field(description="Stable Dima work-item identifier.")
    project_id: str = Field(description="Dima project containing the work item.")
    category: Literal["req", "task", "bug"] = Field(
        description="Normalized Dima work-item category."
    )
    title: str = Field(description="Current Dima work-item title.")
    status: str | None = Field(
        default=None,
        description="Provider status label when Dima returned one.",
    )
    updated_at: str | None = Field(
        default=None,
        description="Provider update timestamp when Dima returned one.",
    )

    @classmethod
    def from_record(cls, record: TodoSourceWorkItem) -> "TodoSourceWorkItemResponse":
        return cls(
            id=record.id,
            project_id=record.project_id,
            category=record.category,
            title=record.title,
            status=record.status,
            updated_at=record.updated_at,
        )


class TodoSourceDraftResponse(BaseModel):
    """Editable Todo fields normalized from one Dima work item."""

    source_type: Literal["dima"] = Field(
        description="Source adapter that produced this editable draft."
    )
    project_id: str = Field(description="Dima project containing the source item.")
    work_item_id: str = Field(description="Dima work-item identifier.")
    category: Literal["req", "task", "bug"] = Field(
        description="Normalized Dima work-item category."
    )
    title: str = Field(description="Editable Todo title derived from Dima.")
    description: str = Field(
        description="Editable Todo description derived from Dima details."
    )
    source_url: str | None = Field(
        default=None,
        description="Dima work-item URL when the provider returned one.",
    )
    source_updated_at: str | None = Field(
        default=None,
        description="Dima update timestamp when the provider returned one.",
    )
    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="Whitelisted Dima field snapshot, such as processor identity.",
    )

    @classmethod
    def from_record(cls, record: TodoSourceDraft) -> "TodoSourceDraftResponse":
        return cls(
            source_type=record.source_type,
            project_id=record.project_id,
            work_item_id=record.work_item_id,
            category=record.category,
            title=record.title,
            description=record.description,
            source_url=record.source_url,
            source_updated_at=record.source_updated_at,
            metadata=record.metadata,
        )


class TodoStatusSchema(_DocumentedEnum):
    """Six product states owned by A while runtime details stay in B."""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    INTERRUPTED = "interrupted"
    PENDING_ACTION = "pending_action"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    __descriptions__ = {
        "not_started": "Created but no stage execution has started.",
        "in_progress": "A Bot stage is actively executing or the Todo is moving between Bot stages.",
        "interrupted": "Execution stopped after runtime recovery was exhausted and can be resumed.",
        "pending_action": "A Human action is planned or a stage is blocked awaiting action.",
        "completed": "All configured stages completed their required gates.",
        "cancelled": "The Todo was explicitly cancelled by a Human.",
    }


class TodoArtifactKindSchema(_DocumentedEnum):
    """Kind-specific rendering contract for a persisted Todo artifact."""

    TEXT = "text"
    FILE = "file"
    URL_LINK = "url_link"
    CODE = "code"

    __descriptions__ = {
        "text": "Inline textual output produced by the Bot.",
        "file": "Object-backed file available through the content endpoint.",
        "url_link": "A named external or internal URL produced by the Bot.",
        "code": "Source code or a code-oriented result produced by the Bot.",
    }


class CreateTodoSourceRequest(BaseModel):
    """Stable external-source identity for an imported Todo."""

    type: Literal["dima"] = Field(description="External source adapter.")
    container_id: str = Field(
        min_length=1,
        max_length=MAX_TODO_SOURCE_CONTAINER_ID_LENGTH,
        description="Dima project containing the selected work item.",
    )
    item_id: str = Field(
        min_length=1,
        max_length=MAX_TODO_SOURCE_ITEM_ID_LENGTH,
        description="Stable Dima work-item identifier used for duplicate prevention.",
    )
    url: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_URL_LENGTH,
        description="Optional Dima work-item URL snapshot.",
    )
    updated_at: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_UPDATED_AT_LENGTH,
        description="Optional Dima update timestamp snapshot.",
    )
    source_owner_id: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_OWNER_ID_LENGTH,
        description="Dima processor identity; never the import trigger actor.",
    )
    source_owner_name: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_OWNER_NAME_LENGTH,
        description="Dima processor display name snapshot.",
    )
    source_status: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_STATUS_LENGTH,
        description="Dima status label snapshot.",
    )
    priority: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_PRIORITY_LENGTH,
        description="Dima priority label snapshot.",
    )
    created_at: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_TIMESTAMP_LENGTH,
        description="Dima creation time snapshot (ISO-8601 with timezone).",
    )
    completed_at: str | None = Field(
        default=None,
        max_length=MAX_TODO_SOURCE_TIMESTAMP_LENGTH,
        description="Dima completion time snapshot (ISO-8601 with timezone).",
    )
    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="Bounded whitelisted Dima field snapshot.",
    )

    @field_validator("metadata", mode="before")
    @classmethod
    def validate_metadata(cls, value: object) -> dict[str, str]:
        return normalize_todo_source_metadata(value)


class CreateTodoExecutorRequest(BaseModel):
    """Single Bot or immutable Bot-team revision selected to execute a Todo."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["bot", "bot_team"] = Field(
        description="Product executor kind selected by the Human."
    )
    id: str = Field(
        min_length=1,
        max_length=MAX_BOT_ID_LENGTH,
        description="Bot identity or Bot-team identity in the selected Space.",
    )
    revision_id: str | None = Field(
        default=None,
        max_length=64,
        description="Required immutable revision for a Bot team; omitted for a single Bot.",
    )

    @model_validator(mode="after")
    def validate_revision(self) -> "CreateTodoExecutorRequest":
        if self.type == "bot" and self.revision_id is not None:
            raise ValueError("revision_id is not allowed for a Bot executor")
        if self.type == "bot_team" and not self.revision_id:
            raise ValueError("revision_id is required for a Bot-team executor")
        return self


class CreateTodoOwnerRequest(BaseModel):
    """Human responsible for the Todo and its explicit approval stages."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(
        min_length=1,
        max_length=MAX_ACTOR_ID_LENGTH,
        description="Stable Human identity responsible for the Todo.",
    )
    user_name: str = Field(
        min_length=1,
        max_length=MAX_ACTOR_NAME_LENGTH,
        description="Human-readable owner name captured for the Todo.",
    )


class CreateTodoRequest(BaseModel):
    """Create one pending Todo in the selected product Space."""

    model_config = ConfigDict(extra="forbid")

    space_id: int = Field(
        gt=0,
        description="Product Space that scopes the Todo and selects its Bots.",
    )
    title: str = Field(
        min_length=1,
        max_length=MAX_TITLE_LENGTH,
        description="Short Todo title shown in the workbench list.",
    )
    description: str = Field(
        max_length=MAX_DESCRIPTION_LENGTH,
        description="Todo objective persisted by A and passed to B when automatically dispatched.",
    )
    bot_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_BOT_ID_LENGTH,
        description="Legacy single-Bot selector retained for compatible callers.",
    )
    executor: CreateTodoExecutorRequest | None = Field(
        default=None,
        description="Product executor selector for either a Bot or Bot team.",
    )
    owner: CreateTodoOwnerRequest | None = Field(
        default=None,
        description="Human responsible for the Todo; required with executor.",
    )
    source: CreateTodoSourceRequest | None = Field(
        default=None,
        description="Imported-source identity; omitted for manually created Todos.",
    )

    @model_validator(mode="after")
    def validate_executor_compatibility(self) -> "CreateTodoRequest":
        if self.bot_id is None and self.executor is None:
            raise ValueError("bot_id or executor must be provided")
        if (
            self.bot_id is not None
            and self.executor is not None
            and self.executor.type != "bot"
        ):
            raise ValueError("bot_id is only allowed with a Bot executor")
        if (
            self.bot_id is not None
            and self.executor is not None
            and self.executor.type == "bot"
            and self.executor.id != self.bot_id
        ):
            raise ValueError("bot_id and executor.id must match for a Bot")
        if self.executor is not None and self.owner is None:
            raise ValueError("owner is required when executor is provided")
        return self


class CreateTodoFromAutoImportRuleRequest(BaseModel):
    """Create one Todo from a Dima item selected by an automatic import rule."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=MAX_TITLE_LENGTH,
        description="Todo title derived from the selected Dima work item.",
    )
    description: str = Field(
        max_length=MAX_DESCRIPTION_LENGTH,
        description="Todo objective derived from the selected Dima work item.",
    )
    source: CreateTodoSourceRequest = Field(
        description="Dima source identity and whitelisted source-field snapshot."
    )


class ProcessTodoAutoImportItemRequest(BaseModel):
    """Process one Dima item selected by an automatic import rule."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=MAX_TITLE_LENGTH,
        description="Todo title derived from the selected Dima work item.",
    )
    description: str = Field(
        max_length=MAX_DESCRIPTION_LENGTH,
        description="Todo objective derived from the selected Dima work item.",
    )
    source: CreateTodoSourceRequest = Field(
        description="Dima source identity and whitelisted source-field snapshot."
    )


class CompleteTodoAutoImportScanRequest(BaseModel):
    """Complete one full scan of all containers configured on a rule."""

    model_config = ConfigDict(extra="forbid")

    cursor_updated_at: datetime = Field(
        description=(
            "Timezone-aware Dima update-time watermark covered by the full scan."
        )
    )


class TodoAutoImportProcessItemResponse(BaseModel):
    """Result of the one-request item processing facade."""

    status: Literal["imported", "updated", "duplicate", "failed"] = Field(
        description="Server-committed outcome for this Dima work-item version."
    )
    todo_id: str | None = Field(
        default=None,
        max_length=64,
        description="Created or existing Todo identifier.",
    )
    progress: TodoAutoImportProgressResponse = Field(
        description="Persisted retry-safe checkpoint for this source version."
    )

    @classmethod
    def from_result(
        cls, result: TodoAutoImportProcessResult
    ) -> "TodoAutoImportProcessItemResponse":
        return cls(
            status=result.status.value,
            todo_id=result.todo_id,
            progress=TodoAutoImportProgressResponse.from_record(result.progress),
        )


class TodoInteractionMentionRequest(BaseModel):
    """One structured Bot mention in a product interaction."""

    actor_type: Literal["bot"] = Field(
        description="Mentioned actor kind; Todo interactions currently support Bots only."
    )
    actor_id: str = Field(
        min_length=1,
        max_length=MAX_BOT_ID_LENGTH,
        description="Identifier of a Bot eligible in the Todo Space.",
    )


class TodoParticipantBindingRequest(BaseModel):
    """Concrete identity supplied for one template participant slot."""

    subject_type: Literal["bot", "human"] = Field(
        description="Identity kind required by the template slot."
    )
    subject_id: str = Field(
        min_length=1,
        max_length=256,
        description="Bot or Human identity used for this Todo instance.",
    )
    subject_name: str | None = Field(
        default=None,
        max_length=256,
        description="Optional display name; Bot names are resolved server-side.",
    )


class CreateTodoFromTemplateRequest(BaseModel):
    """Create a Todo from one published template version."""

    title: str = Field(
        min_length=1,
        max_length=MAX_TITLE_LENGTH,
        description="Concrete Todo title shown in the workbench.",
    )
    description: str = Field(
        max_length=MAX_DESCRIPTION_LENGTH,
        description="Concrete objective executed through the selected template flow.",
    )
    template_id: str = Field(
        min_length=1,
        max_length=64,
        description="Stable Todo template identity selected for this Todo.",
    )
    template_version_id: str = Field(
        min_length=1,
        max_length=64,
        description="Exact published template version pinned to this Todo.",
    )
    participant_bindings: dict[str, TodoParticipantBindingRequest] = Field(
        description="Values for every participant slot required by the template."
    )


class CompleteTodoStageRequest(BaseModel):
    """Complete the current Human stage with an auditable result."""

    summary: str = Field(
        min_length=1,
        max_length=MAX_MESSAGE_LENGTH,
        description="Human-readable completion summary recorded for the stage.",
    )
    idempotency_key: str = Field(
        min_length=1,
        max_length=256,
        description="Caller-stable key that makes stage completion retry-safe.",
    )
    result: dict[str, object] = Field(
        default_factory=dict,
        description=(
            "Optional structured completion result supplied by the Human. Hidden "
            "Product approval stages require result.approved to be a boolean."
        ),
    )


class CancelTodoRequest(BaseModel):
    """Explicit Human cancellation request."""

    reason: str | None = Field(
        default=None,
        max_length=MAX_MESSAGE_LENGTH,
        description="Optional Human-readable reason for cancelling the Todo.",
    )


class TodoStageStatusSchema(_DocumentedEnum):
    """Public state of one expanded Todo stage."""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    COMPLETED = "completed"

    __descriptions__ = {
        "not_started": "The stage has not started.",
        "in_progress": "The stage is currently executing.",
        "blocked": "The stage cannot proceed without an action.",
        "completed": "The stage completed its configured outcome.",
    }


class TodoStagePendingActionSchema(_DocumentedEnum):
    """Reason a stage is waiting for a product action."""

    PLANNED_HUMAN_STAGE = "planned_human_stage"
    BLOCKED = "blocked"

    __descriptions__ = {
        "planned_human_stage": "The template intentionally requires its bound Human to act.",
        "blocked": "Execution cannot continue until the requested action is resolved.",
    }


class TodoStageResponse(BaseModel):
    """Expanded stage timeline item returned for a Todo."""

    stage_instance_id: str = Field(description="Stable expanded stage identifier.")
    todo_id: str = Field(description="Todo that owns this expanded stage.")
    template_version_id: str = Field(
        description="Immutable template version from which the stage was expanded."
    )
    stage_key: str = Field(
        description="Version-local stable key of the source stage definition."
    )
    stage_order: int = Field(description="One-based execution order within the Todo.")
    stage_name: str = Field(description="Human-readable stage name snapshot.")
    purpose: str = Field(description="Reusable product purpose of this stage.")
    stage_kind: str = Field(description="Execution kind, either bot or human.")
    executor_binding_key: str | None = Field(
        description="Participant binding key used to resolve the executor, if any."
    )
    executor_subject_type: str = Field(
        description="Resolved executor identity kind, either bot or human."
    )
    executor_subject_id: str = Field(description="Resolved executor identity.")
    executor_subject_name: str = Field(description="Resolved executor display name.")
    owner_binding_key: str | None = Field(
        description="Participant binding key used to resolve the Human owner, if any."
    )
    owner_user_id: str = Field(description="Resolved Human owner identity.")
    owner_user_name: str = Field(description="Resolved Human owner display name.")
    completion_gate: dict[str, object] = Field(
        description="Deterministic hard artifact gates required for completion."
    )
    status: TodoStageStatusSchema = Field(description="Current stage execution state.")
    collab_context_id: str | None = Field(
        description="Collaboration Context for this stage execution, if dispatched."
    )
    pending_action_kind: TodoStagePendingActionSchema | None = Field(
        description="Reason this stage currently requires product action, if any."
    )
    state_reason: str | None = Field(
        description="Human-readable explanation of the current waiting state, if any."
    )
    requested_action: str | None = Field(
        description="Action requested from a Human before execution can continue, if any."
    )
    started_at: str | None = Field(
        description="ISO-8601 timestamp when the stage first started, if started."
    )
    completed_at: str | None = Field(
        description="ISO-8601 timestamp when the stage completed, if completed."
    )
    created_at: str = Field(description="ISO-8601 stage creation timestamp.")
    updated_at: str = Field(description="ISO-8601 last-modified timestamp.")

    @classmethod
    def from_record(cls, record: TodoStageRecord) -> "TodoStageResponse":
        import json

        try:
            gate = json.loads(record.completion_gate_json)
        except (TypeError, json.JSONDecodeError):
            gate = {}
        return cls(
            stage_instance_id=record.stage_instance_id,
            todo_id=record.todo_id,
            template_version_id=record.template_version_id,
            stage_key=record.stage_key,
            stage_order=record.stage_order,
            stage_name=record.stage_name,
            purpose=record.purpose,
            stage_kind=record.stage_kind,
            executor_binding_key=record.executor_binding_key,
            executor_subject_type=record.executor_subject_type,
            executor_subject_id=record.executor_subject_id,
            executor_subject_name=record.executor_subject_name,
            owner_binding_key=record.owner_binding_key,
            owner_user_id=record.owner_user_id,
            owner_user_name=record.owner_user_name,
            completion_gate=gate if isinstance(gate, dict) else {},
            status=TodoStageStatusSchema(record.status.value),
            collab_context_id=record.collab_context_id,
            pending_action_kind=(
                TodoStagePendingActionSchema(record.pending_action_kind.value)
                if record.pending_action_kind is not None
                else None
            ),
            state_reason=record.state_reason,
            requested_action=record.requested_action,
            started_at=record.started_at.isoformat() if record.started_at else None,
            completed_at=record.completed_at.isoformat()
            if record.completed_at
            else None,
            created_at=record.created_at.isoformat(),
            updated_at=record.updated_at.isoformat(),
        )


class TodoProductStateSyncResponse(BaseModel):
    """Result of synchronizing one Todo with its Product runtime state."""

    todo_id: str = Field(description="A-owned Todo identifier that was synchronized.")
    synced: bool = Field(
        description="Whether an active Product runtime fact was found and processed."
    )
    transitioned: bool = Field(
        description="Whether the persisted Todo state changed during this request."
    )
    notification_status: (
        Literal["published", "already_published", "skipped", "failed"] | None
    ) = Field(
        default=None,
        description="Bounded notification result for this runtime fact.",
    )

    @classmethod
    def from_record(
        cls, record: TodoProductStateSyncResult
    ) -> "TodoProductStateSyncResponse":
        return cls(
            todo_id=record.todo_id,
            synced=record.synced,
            transitioned=record.transitioned,
            notification_status=(
                record.notification_status.value
                if record.notification_status is not None
                else None
            ),
        )


class CreateTodoInteractionRequest(BaseModel):
    """Append one Human interaction event in the B collaboration Context."""

    message: str = Field(
        min_length=1,
        max_length=MAX_MESSAGE_LENGTH,
        description="Feedback or supplementary instruction for the pending execution.",
    )
    reply_to_event_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_EVENT_ID_LENGTH,
        description="Stable interaction event being replied to; floor numbers are presentation-only.",
    )
    mentions: list[TodoInteractionMentionRequest] = Field(
        default_factory=list,
        max_length=MAX_INTERACTION_MENTIONS,
        description="Structured Bot mentions; persistence does not wake or run the mentioned Bots.",
    )


class TodoAcceptanceTargetRequest(BaseModel):
    """Stable event or artifact selected as a rejection problem point."""

    kind: Literal["event", "artifact"] = Field(
        description="Whether the rejection target identifies an event or artifact."
    )
    id: str = Field(
        min_length=1,
        max_length=max(MAX_EVENT_ID_LENGTH, MAX_ARTIFACT_ID_LENGTH),
        description="Stable identifier of the selected event or artifact.",
    )
    floor: int = Field(gt=0, description="Presentation-only interaction floor.")


class SubmitTodoAcceptanceRequest(BaseModel):
    """Approve or reject the execution currently pending acceptance."""

    decision_id: str = Field(
        min_length=1,
        max_length=MAX_ACCEPTANCE_ID_LENGTH,
        description="Client-stable idempotency identifier for this Human decision.",
    )
    verdict: Literal["approved", "rejected"] = Field(
        description=(
            "Human decision for the pending execution: approve to complete it, "
            "or reject and return it to the original Bot session for rework."
        )
    )
    message: str | None = Field(
        default=None,
        max_length=MAX_MESSAGE_LENGTH,
        description="Full rejection instruction, or an optional approval note.",
    )
    targets: list[TodoAcceptanceTargetRequest] = Field(
        default_factory=list,
        max_length=MAX_ACCEPTANCE_TARGETS,
        description="Stable interaction event/artifact references selected on rejection.",
    )


class TodoArtifactResponse(BaseModel):
    """Executed result returned by B for one event."""

    artifact_id: str | None = Field(
        description="B-owned artifact identifier, if B provided one.",
    )
    name: str = Field(description="Display name of the produced artifact.")
    url: str = Field(
        description="Address from which the artifact can be opened or downloaded."
    )


class TodoArtifactRecordResponse(BaseModel):
    """One persisted Todo execution artifact."""

    artifact_id: str = Field(description="A-owned persisted artifact identifier.")
    todo_id: str = Field(description="Todo that owns this artifact.")
    todo_execution_id: str = Field(
        description="Todo execution generation that reported this artifact."
    )
    artifact_name: str = Field(description="Human-readable artifact display name.")
    kind: TodoArtifactKindSchema = Field(
        description="Rendering and validation kind of this artifact."
    )
    content: dict[str, object] = Field(
        description=(
            "Kind-specific public artifact content; internal object-storage IDs are omitted."
        )
    )
    created_at: str = Field(
        description="Artifact creation timestamp in ISO-8601 format."
    )

    @classmethod
    def from_record(cls, record: TodoArtifactRecord) -> "TodoArtifactRecordResponse":
        content = dict(record.content)
        if record.artifact_kind is TodoArtifactKind.FILE:
            content.pop("storage_id", None)
        return cls(
            artifact_id=record.artifact_id,
            todo_id=record.todo_id,
            todo_execution_id=record.execution_id,
            artifact_name=record.artifact_name,
            kind=TodoArtifactKindSchema(record.artifact_kind.value),
            content=content,
            created_at=record.created_at.isoformat(),
        )


class TodoEventResponse(BaseModel):
    """Normalized B collaboration event returned through A."""

    event_id: str = Field(description="B-owned immutable event identifier.")
    event_seq: int = Field(
        description="Monotonic sequence of this event inside the collaboration Context."
    )
    event_type: str = Field(
        description="B event type, such as task.created or user_interaction.posted."
    )
    actor_id: str = Field(
        description="Identifier of the human, Bot, or system that produced the event."
    )
    actor_type: str = Field(description="Actor kind, such as human, bot, or system.")
    content: str = Field(
        description="Primary text or status content carried by the event."
    )
    execution_id: str = Field(
        description="B execution identifier that owns this event."
    )
    context_version: int | None = Field(
        description="B Context version after this event, or null when unavailable."
    )
    status: str | None = Field(
        description="B execution status after this event, if reported."
    )
    artifacts: list[TodoArtifactResponse] = Field(
        description="Artifacts produced by the execution at this event."
    )
    created_at: str = Field(
        description="B event creation timestamp in ISO-8601 format."
    )

    @classmethod
    def from_record(cls, record: TodoEventRecord) -> "TodoEventResponse":
        return cls(
            event_id=record.event_id,
            event_seq=record.event_seq,
            event_type=record.event_type,
            actor_id=record.actor_id,
            actor_type=record.actor_type,
            content=record.content,
            execution_id=record.execution_id,
            context_version=record.context_version,
            status=record.status,
            artifacts=[
                TodoArtifactResponse(
                    artifact_id=item.artifact_id,
                    name=item.name,
                    url=item.url,
                )
                for item in record.artifacts
            ],
            created_at=record.created_at,
        )


class TodoInteractionResponse(TodoEventResponse):
    """Richer Human/Bot interaction event including its complete B payload."""

    payload: dict[str, object] = Field(
        default_factory=dict,
        description=(
            "Complete B event payload retained for interaction content and "
            "rejection target presentation."
        ),
    )

    @classmethod
    def from_record(cls, record: TodoEventRecord) -> "TodoInteractionResponse":
        compact = TodoEventResponse.from_record(record)
        return cls(**compact.model_dump(), payload=dict(record.payload))


class TodoResponse(BaseModel):
    """Public Todo payload including its responsible Human projection."""

    todo_id: str = Field(description="A-owned Todo identifier.")
    space_id: int = Field(description="Product Space containing this Todo.")
    title: str = Field(description="Todo title shown in the workbench.")
    description: str = Field(
        description="Todo objective persisted by A and passed to B at dispatch time."
    )
    bot_id: str = Field(description="Bot selected to execute the Todo.")
    bot_name: str = Field(
        description="Snapshot of the Bot name taken when the Todo was created."
    )
    status: TodoStatusSchema = Field(
        description="A-owned persisted Todo product state."
    )
    collab_context_id: str | None = Field(
        description="B collaboration Context identifier, present only after successful dispatch."
    )
    created_at: str = Field(description="ISO-8601 creation timestamp of the Todo.")
    updated_at: str = Field(description="ISO-8601 last-update timestamp of the Todo.")
    template_id: str = Field(description="Template identity used to create this Todo.")
    template_version_id: str = Field(
        description="Immutable published template version used by this Todo."
    )
    template_name_snapshot: str = Field(
        description="Template name captured when this Todo was created."
    )
    current_stage_instance_id: str | None = Field(
        description="Current expanded stage instance, when stage execution exists."
    )
    pending_action_kind: str | None = Field(
        description="Why the Todo is waiting for an explicit Human action, if any."
    )
    state_reason: str | None = Field(
        description="Current product-state reason, if any."
    )
    requested_action: str | None = Field(
        description="Action requested from the Human, if any."
    )
    owner_id: str = Field(
        description="Responsible Human identity, with legacy rows projected from created_by."
    )
    owner_name: str = Field(
        description="Responsible Human display name when captured by the product flow."
    )
    source_type: Literal["manual", "dima"] = Field(
        default="manual",
        description="Creation channel; a Todo without an external source was created manually.",
    )
    completed_at: str | None = Field(
        default=None,
        description="ISO-8601 completion timestamp of the final completed stage.",
    )
    source_container_id: str | None = Field(
        default=None,
        description="Dima workspace or project identifier snapshotted at import.",
    )
    source_status: str | None = Field(
        default=None,
        description="Latest Dima status label snapshot.",
    )
    source_owner_id: str = Field(
        default="",
        description="Dima processor identity mapped separately from the import actor.",
    )
    source_owner_name: str = Field(
        default="",
        description="Dima processor display name snapshot.",
    )
    priority: str | None = Field(
        default=None,
        description="Latest Dima priority label snapshot.",
    )
    import_trigger_type: Literal["manual", "auto"] | None = Field(
        default=None,
        description="Trigger of the latest import attempt.",
    )
    imported_by: str = Field(
        default="",
        description="Actual operator of the latest import attempt.",
    )
    product_runtime_status: (
        Literal[
            "ready",
            "retryable_failure",
            "not_applicable",
            "binding_conflict",
            "invalid_binding",
        ]
        | None
    ) = Field(
        default=None,
        description="Dynamic Product runtime binding result when explicitly checked.",
    )

    @classmethod
    def from_record(
        cls,
        record: TodoRecord,
        *,
        product_runtime_status: TodoProductColletStatus | None = None,
    ) -> "TodoResponse":
        return cls(
            todo_id=record.todo_id,
            space_id=record.space_id,
            title=record.title,
            description=record.description,
            bot_id=record.bot_id,
            bot_name=record.bot_name,
            status=TodoStatusSchema(record.status.value),
            collab_context_id=record.collab_context_id,
            created_at=record.created_at.isoformat(),
            updated_at=record.updated_at.isoformat(),
            template_id=record.template_id,
            template_version_id=record.template_version_id,
            template_name_snapshot=record.template_name_snapshot,
            current_stage_instance_id=record.current_stage_instance_id,
            pending_action_kind=record.pending_action_kind,
            state_reason=record.state_reason,
            requested_action=record.requested_action,
            owner_id=record.owner_id,
            owner_name=record.owner_name,
            source_type=record.source_type,
            completed_at=record.completed_at.isoformat()
            if record.completed_at
            else None,
            source_container_id=record.source_container_id,
            source_status=record.source_status,
            source_owner_id=record.source_owner_id,
            source_owner_name=record.source_owner_name,
            priority=record.priority,
            import_trigger_type=record.import_trigger_type,
            imported_by=record.imported_by,
            product_runtime_status=(
                product_runtime_status.value
                if product_runtime_status is not None
                else None
            ),
        )


class TodoImportAuditResponse(BaseModel):
    """One append-only unified Dima import attempt."""

    audit_id: str = Field(description="Stable import-attempt identifier.")
    todo_id: str | None = Field(
        default=None,
        description="Todo created or refreshed by this attempt, when it exists.",
    )
    space_id: int = Field(description="Product Space that owns the attempt.")
    source_type: str = Field(description="External source adapter, e.g. dima.")
    source_container_id: str = Field(description="Dima workspace or project id.")
    source_item_id: str = Field(description="Stable Dima work-item id.")
    trigger_type: Literal["manual", "auto"] = Field(
        description="Whether this attempt was triggered manually or automatically.",
    )
    imported_by: str = Field(description="Actual operator or system identity.")
    source_owner_id: str = Field(description="Dima processor identity snapshot.")
    source_owner_name: str = Field(description="Dima processor display name.")
    todo_owner_id: str = Field(description="Mapped platform Todo owner identity.")
    todo_owner_name: str = Field(description="Mapped platform Todo owner name.")
    source_status: str | None = Field(default=None)
    platform_status: str | None = Field(default=None)
    priority: str | None = Field(default=None)
    rule_id: str | None = Field(
        default=None,
        description="Automatic import rule id for auto-triggered attempts.",
    )
    trace_id: str | None = Field(
        default=None,
        description="Caller trace id used to correlate one import process.",
    )
    triggered_at: str | None = Field(
        default=None,
        description="ISO-8601 trigger time supplied by the caller.",
    )
    outcome: Literal["created", "updated", "unchanged", "failed"] = Field(
        description="Business outcome of this attempt.",
    )
    error_code: str | None = Field(default=None)
    error_detail: str = Field(default="")
    created_at: str = Field(description="ISO-8601 attempt timestamp.")

    @classmethod
    def from_record(cls, record: TodoImportAuditRecord) -> "TodoImportAuditResponse":
        return cls(
            audit_id=record.audit_id,
            todo_id=record.todo_id,
            space_id=record.space_id,
            source_type=record.source_type,
            source_container_id=record.source_container_id,
            source_item_id=record.source_item_id,
            trigger_type=record.trigger_type.value,
            imported_by=record.imported_by,
            source_owner_id=record.source_owner_id,
            source_owner_name=record.source_owner_name,
            todo_owner_id=record.todo_owner_id,
            todo_owner_name=record.todo_owner_name,
            source_status=record.source_status,
            platform_status=record.platform_status,
            priority=record.priority,
            rule_id=record.rule_id,
            trace_id=record.trace_id,
            triggered_at=(
                record.triggered_at.isoformat()
                if record.triggered_at is not None
                else None
            ),
            outcome=record.outcome.value,
            error_code=record.error_code,
            error_detail=record.error_detail,
            created_at=record.created_at.isoformat(),
        )
