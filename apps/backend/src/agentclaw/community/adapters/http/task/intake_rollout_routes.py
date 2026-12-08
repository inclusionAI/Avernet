"""Read-only internal task-intake rollout endpoint for Bot runtime."""

from __future__ import annotations

from fastapi import APIRouter, Request

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.task.schemas_settings import (
    TaskIntakeRolloutStateDTO,
)
from agentclaw.community.core.task.task_dispatch.task_settings import (
    TASK_INTAKE_ROLLOUT_PERCENT,
    TaskSettingsServiceProtocol,
)
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()

router = APIRouter()


@router.get(
    "/intake-rollout",
    response_model=Envelope[TaskIntakeRolloutStateDTO],
    response_model_exclude_none=True,
)
@envelope_errors
async def get_task_intake_rollout(
    request: Request,
    service: TaskSettingsServiceProtocol = Injected(TaskSettingsServiceProtocol),  # noqa: B008
) -> Envelope[TaskIntakeRolloutStateDTO]:
    """Return only the runtime rollout percent for the task-intake gate."""
    env = get_current_env()
    value = service.get_value(
        setting_type=TASK_INTAKE_ROLLOUT_PERCENT,
        env=env,
    )
    state = TaskIntakeRolloutStateDTO(percent=int(value), env=env)
    logger.info(
        "[task][intake_rollout] GET env=%s percent=%s",
        env,
        state.percent,
    )
    return envelope(state, request)
