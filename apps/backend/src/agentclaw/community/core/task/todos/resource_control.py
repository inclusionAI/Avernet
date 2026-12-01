"""Task-config-backed admission policy for the automatic Todo scheduler."""

from __future__ import annotations

import json

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus

DEFAULT_MAX_RUN_NUMS = 10


class TodoResourceControl:
    """Check persisted team occupancy before admitting a not-started Todo.

    The scheduler owns the distributed lease and serializes admission. This
    internal policy neither reserves a runtime nor changes any Todo state.
    """

    def __init__(
        self,
        repository: TodoRepositoryProtocol,
        configs: TaskConfigRepositoryProtocol,
        env: str,
    ) -> None:
        self._repository = repository
        self._configs = configs
        self._env = env

    def can_start(self, todo: TodoRecord) -> bool:
        if todo.status is not TodoStatus.NOT_STARTED or not todo.template_id:
            return True
        maximum = self._maximum(todo.template_id)
        active = self._repository.count_active_todos_by_template(
            template_id=todo.template_id,
        )
        return active < maximum

    def _maximum(self, template_id: str) -> int:
        name = f"todo_max_run_nums_{template_id}"
        row = self._configs.get_by_name(env=self._env, config_name=name)
        if row is None:
            return DEFAULT_MAX_RUN_NUMS
        error = f"task_config {name} must be a single_string non-negative integer"
        if row.config_type != "single_string":
            raise ValidationError(error)
        try:
            value = json.loads(row.config_value)
        except (ValueError, TypeError) as exc:
            raise ValidationError(error) from exc
        if (
            not isinstance(value, str)
            or not value.strip().isascii()
            or not value.strip().isdecimal()
        ):
            raise ValidationError(error)
        return int(value.strip())
