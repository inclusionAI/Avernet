"""Endpoint coverage for the Bot-runtime task-intake rollout read."""

from __future__ import annotations

from agentclaw.community.api.system_config_service import (
    SystemConfigServiceProtocol,
)
from agentclaw.community.core.task.task_dispatch.task_settings import (
    CATEGORY,
    TASK_INTAKE_ROLLOUT_PERCENT_KEY,
)
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_ROLLOUT_PATH = "/api/v1/collaboration/tasks/intake-rollout"


def _seed_config(world, value) -> None:
    env = get_current_env()
    configs = world.get(SystemConfigServiceProtocol)
    configs.create_category(
        category=CATEGORY,
        category_name="Task configuration",
        env=env,
        operator="seeder",
    )
    configs.set_config(
        category=CATEGORY,
        config_key=TASK_INTAKE_ROLLOUT_PERCENT_KEY,
        config_value=value,
        env=env,
        description="Task intake rollout endpoint coverage seed",
        operator="seeder",
    )


@endpoint_test(
    method="GET",
    path=_ROLLOUT_PATH,
    scenario="happy",
    seed=lambda world: _seed_config(world, "0"),
    input=CaseInput(),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"percent": 0, "env": get_current_env()}},
    ),
)
def rollout_happy():
    """Bot runtime reads the configured rollout percent; no login identity is read."""


@endpoint_test(
    method="GET",
    path=_ROLLOUT_PATH,
    scenario="error",
    seed=lambda world: _seed_config(world, "invalid"),
    input=CaseInput(),
    expect=ExpectError(status=500),
)
def rollout_error():
    """A persisted malformed rollout value is rejected by the settings service."""
