"""HTTP schema for the Todo product state-sync result."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from agentclaw.community.core.task.todos.product_state_sync_models import (
    TodoProductStateSyncResult,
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


__all__ = ["TodoProductStateSyncResponse"]
