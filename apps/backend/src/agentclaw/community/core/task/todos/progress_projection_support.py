"""Shared helpers for incremental Product progress projection services."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.progress_projection_models import (
    TodoProgressPhase,
)


def phase_progress_step_id(
    *,
    todo_id: str,
    stage_rollout_id: int,
    phase: TodoProgressPhase,
) -> str:
    digest = hashlib.sha256(
        f"{todo_id}:{stage_rollout_id}:{phase.value}".encode()
    ).hexdigest()[:32]
    return f"tps_{phase.value}_{digest}"


def last_sync_message_id(messages: list[Any]) -> str:
    if not messages:
        return "empty"
    tail = messages[-1]
    if not isinstance(tail, dict):
        return f"message-{len(messages)}"
    for key in ("message_id", "id"):
        value = tail.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return f"message-{len(messages)}"


def message_occurred_at(messages: list[Any], now: datetime) -> str:
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        for key in ("created_at", "timestamp"):
            value = message.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


__all__ = [
    "last_sync_message_id",
    "message_occurred_at",
    "phase_progress_step_id",
]
