"""HTTP schema for the Todo detail payload."""

from __future__ import annotations

from pydantic import Field

from agentclaw.community.core.task.todos.models import TodoRecord
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoProductColletStatus,
)

from .schemas import TodoResponse


class TodoDetailResponse(TodoResponse):
    """Todo detail payload enriched with its captured external source URL."""

    can_cancel: bool = Field(
        description=(
            "Whether the authenticated Human may cancel this non-terminal Todo."
        )
    )
    source_url: str | None = Field(
        default=None,
        description=(
            "Dima work-item URL captured when the Todo was imported; null for "
            "manually created Todos and historical imports without a saved URL."
        ),
    )

    @classmethod
    def from_record(
        cls,
        record: TodoRecord,
        *,
        can_cancel: bool,
        product_runtime_status: TodoProductColletStatus | None = None,
    ) -> "TodoDetailResponse":
        base = TodoResponse.from_record(
            record,
            product_runtime_status=product_runtime_status,
        )
        return cls(
            **base.model_dump(),
            can_cancel=can_cancel,
            source_url=record.source_url,
        )
