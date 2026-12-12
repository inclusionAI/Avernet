"""Parse Todo Product cancellation scheduler configuration."""

from __future__ import annotations

from typing import Any

from agentclaw.community.di.modules.config_module import _as_bool, _as_int
from agentclaw.community.di.todo_config import TodoProductCancellationSchedulerConfig


_TODO_KEYS = {
    "scheduler",
    "auto_import_scheduler",
    "progress_projection",
    "state_sync",
    "product_interaction_retry",
    "gate_failure_retry",
    "product_cancellation",
    "dima_source",
}
_SCHEDULER_KEYS = {
    "enabled",
    "interval",
    "interval_jitter",
    "batch_size",
    "lock_ttl",
}


def parse_todo_product_cancellation_config(
    todo_block: Any,
) -> TodoProductCancellationSchedulerConfig:
    if not isinstance(todo_block, dict):
        raise ValueError("todo must be a mapping")
    unknown_todo_keys = set(todo_block) - _TODO_KEYS
    if unknown_todo_keys:
        raise ValueError("unknown todo key: " + next(iter(unknown_todo_keys)))

    scheduler_block = todo_block.get("product_cancellation")
    if scheduler_block is None:
        return TodoProductCancellationSchedulerConfig()
    if not isinstance(scheduler_block, dict):
        raise ValueError("todo.product_cancellation must be a mapping")
    unknown = set(scheduler_block) - _SCHEDULER_KEYS
    if unknown:
        raise ValueError(
            "unknown todo.product_cancellation key: " + next(iter(unknown))
        )

    default = TodoProductCancellationSchedulerConfig()
    try:
        enabled = _as_bool(scheduler_block.get("enabled", default.enabled))
    except (TypeError, ValueError) as exc:
        raise ValueError("todo.product_cancellation.enabled must be a boolean") from exc

    parsed_int_fields: dict[str, int] = {}
    required_min = {
        "interval": 1,
        "interval_jitter": 0,
        "batch_size": 1,
        "lock_ttl": 1,
    }
    for name, minimum in required_min.items():
        try:
            value = _as_int(scheduler_block.get(name, getattr(default, name)))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"todo.product_cancellation.{name} must be an integer"
            ) from exc
        if value < minimum:
            raise ValueError(
                f"todo.product_cancellation.{name} must be an integer >= {minimum}"
            )
        parsed_int_fields[name] = value
    if parsed_int_fields["lock_ttl"] <= parsed_int_fields["interval_jitter"]:
        raise ValueError(
            "todo.product_cancellation.lock_ttl must be greater than interval_jitter"
        )
    return TodoProductCancellationSchedulerConfig(
        enabled=enabled,
        **parsed_int_fields,
    )
