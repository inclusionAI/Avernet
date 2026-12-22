"""HTTP schemas for Todo user-action metrics events."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TodoUserActionEventNameSchema = Literal[
    "todo_list_view",
    "todo_detail_view",
    "todo_search",
    "todo_create_manual",
    "todo_create_from_dima",
]


class CreateTodoUserActionEventRequest(BaseModel):
    """One successful product action; actor identity is never accepted."""

    event_id: str = Field(
        min_length=1,
        max_length=128,
        description="Client-generated idempotency identity for this action.",
    )
    event_name: TodoUserActionEventNameSchema = Field(
        description="Product-level action being reported.",
    )
    space_id: int | None = Field(
        default=None,
        gt=0,
        description="Space visited or in which a list/search/import occurred.",
    )
    todo_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Todo opened or created, when the action targets exactly one Todo.",
    )


class TodoUserActionEventResponse(BaseModel):
    """Idempotent result for one accepted metrics event."""

    event_id: str = Field(description="Stable client-generated event identity.")
    event_name: TodoUserActionEventNameSchema = Field(
        description="Recorded product-level action.",
    )
    created: bool = Field(
        description="True when this request appended a new event; false for a retry.",
    )
