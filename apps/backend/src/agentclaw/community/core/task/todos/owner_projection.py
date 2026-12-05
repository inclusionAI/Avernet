"""Shared Todo owner projection used by the persistence write path."""

from __future__ import annotations

from typing import Iterable

from agentclaw.community.core.task.todos.stage_models import TodoParticipantBinding


def resolve_owner_user_id(
    participant_bindings: Iterable[TodoParticipantBinding],
    *,
    fallback: str,
) -> str:
    """Return the same human owner ``TodoModel._owner_projection`` resolves."""

    for binding in participant_bindings:
        if binding.key != "todo_owner" or binding.subject_type != "human":
            continue
        subject_id = binding.subject_id.strip()
        if subject_id:
            return subject_id
    return fallback
