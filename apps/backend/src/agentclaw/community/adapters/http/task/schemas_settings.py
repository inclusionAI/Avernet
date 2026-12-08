"""Task settings HTTP DTOs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TaskSettingType = Literal[
    "search_skill",
    "skill_report_enabled",
    "harness_poller",
    "relay_execution",
    "relay_group_viewer_user_ids",
    "task_intake_rollout_percent",
]

_TASK_SWITCH_TYPES = frozenset(
    {"search_skill", "skill_report_enabled", "harness_poller", "relay_execution"}
)
_VALUE_SETTING_TYPES = frozenset({
    "relay_group_viewer_user_ids",
    "task_intake_rollout_percent",
})


def _validate_setting_payload(
    setting_type: str,
    enabled: bool | None,
    value: str | None,
) -> None:
    if setting_type in _TASK_SWITCH_TYPES:
        if enabled is None:
            raise ValueError(f"{setting_type} requires enabled")
        if value is not None:
            raise ValueError(f"{setting_type} does not accept value")
    elif setting_type in _VALUE_SETTING_TYPES:
        if enabled is not None:
            raise ValueError(f"{setting_type} does not accept enabled")
        if value is None or not value.strip():
            raise ValueError(f"{setting_type} requires a non-empty value")
        if setting_type == "task_intake_rollout_percent":
            try:
                percent = int(value, 10)
            except ValueError as exc:
                raise ValueError(
                    "task_intake_rollout_percent requires an integer"
                ) from exc
            if not 0 <= percent <= 100:
                raise ValueError("task_intake_rollout_percent requires 0-100")
    else:
        raise ValueError(f"unsupported task setting type: {setting_type}")


class TaskSettingRequestDTO(BaseModel):
    """Set one task switch or configuration item."""

    model_config = ConfigDict(extra="ignore")

    setting_type: TaskSettingType = Field(..., description="任务配置项类型")
    enabled: bool | None = Field(None, description="任务开关状态")
    value: str | None = Field(None, description="任务配置项值")

    @model_validator(mode="after")
    def validate_setting_payload(self) -> "TaskSettingRequestDTO":
        _validate_setting_payload(self.setting_type, self.enabled, self.value)
        return self


class TaskIntakeRolloutStateDTO(BaseModel):
    """Current task-intake rollout percentage for Bot runtime."""

    model_config = ConfigDict(extra="forbid")

    percent: int = Field(ge=0, le=100, description="Task intake rollout percent")
    env: str = Field(description="Effective environment (prod/pre/dev)")


class TaskSettingStateDTO(BaseModel):
    """Current state of one task switch or configuration item."""

    model_config = ConfigDict(extra="ignore")

    setting_type: TaskSettingType = Field(..., description="任务配置项类型")
    enabled: bool | None = Field(None, description="当前任务开关状态")
    value: str | None = Field(None, description="当前任务配置项值")
    env: str = Field(..., description="生效环境(prod/pre/dev)")

    @model_validator(mode="after")
    def validate_setting_payload(self) -> "TaskSettingStateDTO":
        _validate_setting_payload(self.setting_type, self.enabled, self.value)
        return self
