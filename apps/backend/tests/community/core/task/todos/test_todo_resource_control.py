from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.task_config.models import TaskConfigRecord
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.resource_control import TodoResourceControl


def _todo(**changes) -> TodoRecord:
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    return replace(
        TodoRecord(
            todo_id="todo_1",
            space_id=7,
            title="Task",
            description="",
            bot_id="bot_1",
            bot_name="Bot",
            status=TodoStatus.NOT_STARTED,
            collab_context_id=None,
            created_by="user_1",
            created_at=now,
            updated_at=now,
            template_id="team_1",
        ),
        **changes,
    )


class _Repository:
    def __init__(self, active=0):
        self.active = active
        self.calls = []

    def count_active_todos_by_template(self, *, template_id):
        self.calls.append(template_id)
        return self.active


class _Configs:
    def __init__(self, value=None, *, kind="single_string", error=None):
        self.value, self.kind, self.error = value, kind, error
        self.calls = []

    def get_by_name(self, *, env, config_name):
        self.calls.append((env, config_name))
        if self.error:
            raise self.error
        if self.value is None:
            return None
        return TaskConfigRecord(
            id=1,
            config_name=config_name,
            config_type=self.kind,
            config_value=self.value,
            env=env,
            creator=None,
            modifier=None,
            gmt_create=None,
            gmt_modify=None,
        )


@pytest.mark.parametrize(
    "active,allowed", [(0, True), (49, True), (50, False), (51, False)]
)
def test_missing_config_defaults_to_fifty(active, allowed):
    repository, configs = _Repository(active), _Configs()
    policy = TodoResourceControl(repository, configs, "test")

    assert policy.can_start(_todo()) is allowed
    assert configs.calls == [("test", "todo_max_run_nums_team_1")]
    assert repository.calls == ["team_1"]


@pytest.mark.parametrize(
    "value,active,allowed",
    [("2", 1, True), ("2", 2, False), ("0", 0, False), (" 12 ", 11, True)],
)
def test_configured_limit_including_paused_team(value, active, allowed):
    policy = TodoResourceControl(
        _Repository(active), _Configs(json.dumps(value)), "test"
    )
    assert policy.can_start(_todo()) is allowed


@pytest.mark.parametrize(
    "value,kind",
    [
        ("broken", "single_string"),
        ('"abc"', "single_string"),
        ('"-1"', "single_string"),
        ('"1.5"', "single_string"),
        ('""', "single_string"),
        ("true", "single_string"),
        ("3", "single_string"),
        ('["3"]', "set"),
        ('"3"', "bool"),
        ('"３"', "single_string"),
    ],
)
def test_invalid_config_fails_closed(value, kind):
    policy = TodoResourceControl(_Repository(), _Configs(value, kind=kind), "test")
    with pytest.raises(ValidationError, match="single_string non-negative integer"):
        policy.can_start(_todo())


def test_config_read_failure_does_not_fall_back_to_the_default():
    policy = TodoResourceControl(
        _Repository(), _Configs(error=RuntimeError("db down")), "test"
    )
    with pytest.raises(RuntimeError, match="db down"):
        policy.can_start(_todo())


@pytest.mark.parametrize(
    "changes",
    [
        {"template_id": ""},
        {"status": TodoStatus.IN_PROGRESS},
        {"status": TodoStatus.PENDING_ACTION},
    ],
)
def test_ungrouped_todos_and_active_compensation_are_not_gated(changes):
    repository, configs = (
        _Repository(20),
        _Configs(error=AssertionError("unexpected read")),
    )
    policy = TodoResourceControl(repository, configs, "test")
    assert policy.can_start(_todo(**changes)) is True
    assert configs.calls == repository.calls == []


def test_policy_reads_current_config_and_occupancy_on_each_check():
    repository, configs = _Repository(0), _Configs('"1"')
    policy = TodoResourceControl(repository, configs, "test")
    assert policy.can_start(_todo()) is True
    repository.active = 1
    assert policy.can_start(_todo()) is False
    configs.value = '"2"'
    assert policy.can_start(_todo()) is True
