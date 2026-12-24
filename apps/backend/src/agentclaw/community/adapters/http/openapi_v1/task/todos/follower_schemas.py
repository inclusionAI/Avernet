"""HTTP schema for caller-relative Todo follower state."""

from __future__ import annotations

from pydantic import BaseModel, Field

from agentclaw.community.core.task.todos.follower_models import TodoFollowerState


class TodoFollowerStateResponse(BaseModel):
    """Caller-relative follower facts returned by follow endpoints and detail."""

    todo_id: str = Field(description="Todo whose follower relation was inspected.")
    user_id: str = Field(description="Authenticated Human the state belongs to.")
    is_following: bool = Field(
        description="Whether the caller currently has an active follower relation."
    )
    is_owner: bool = Field(
        description="Whether the caller is the Todo owner via the OWNER binding."
    )
    is_related: bool = Field(
        description="True when the caller is the owner or an active follower."
    )
    follower_count: int = Field(
        ge=0, description="Number of active followers for this Todo."
    )

    @classmethod
    def from_state(cls, state: TodoFollowerState) -> "TodoFollowerStateResponse":
        return cls(
            todo_id=state.todo_id,
            user_id=state.user_id,
            is_following=state.is_following,
            is_owner=state.is_owner,
            is_related=state.is_related,
            follower_count=state.follower_count,
        )


__all__ = ["TodoFollowerStateResponse"]
