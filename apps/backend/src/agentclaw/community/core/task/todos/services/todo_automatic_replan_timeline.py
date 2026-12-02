"""Project automatic gate-failure replans into Todo Assistant timeline facts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
    TodoProductInteractionTimelineEvent,
    TodoProductInteractionTimelineEventType,
)
from agentclaw.community.core.task.todos.stage_models import TodoStageRecord

_MAX_ID_LENGTH = 256


@dataclass(frozen=True)
class AutomaticAdjustment:
    """One validated automatic replan with exact source/successor rollouts."""

    adjustment_id: str
    source_rollout_id: int
    target_rollout_id: int
    occurred_at: str
    message: str
    stage_adjustments: tuple[dict[str, Any], ...]


def automatic_adjustments(runtime: object) -> tuple[AutomaticAdjustment, ...]:
    control = getattr(runtime, "multi_rollout_control", None)
    values = control.get("automatic_adjustments", []) if isinstance(control, dict) else []
    result: list[AutomaticAdjustment] = []
    if not isinstance(values, list):
        return ()
    for item in values:
        if not isinstance(item, dict):
            continue
        adjustment_id = _safe_text(item.get("adjustment_id"), _MAX_ID_LENGTH)
        source = item.get("source_rollout_id")
        target = item.get("target_rollout_id")
        occurred_at = item.get("occurred_at")
        if (
            not adjustment_id
            or type(source) is not int
            or type(target) is not int
            or type(occurred_at) is not int
        ):
            continue
        stage_adjustments = item.get("stage_adjustments", [])
        result.append(
            AutomaticAdjustment(
                adjustment_id=adjustment_id,
                source_rollout_id=source,
                target_rollout_id=target,
                occurred_at=datetime.fromtimestamp(
                    occurred_at, tz=timezone.utc
                ).isoformat(),
                message=_safe_text(
                    item.get("message"), MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH
                ),
                stage_adjustments=(
                    tuple(
                        value
                        for value in stage_adjustments
                        if isinstance(value, dict)
                    )
                    if isinstance(stage_adjustments, list)
                    else ()
                ),
            )
        )
    return tuple(result)


def automatic_adjustment_events(
    todo_id: str,
    adjustments: tuple[AutomaticAdjustment, ...],
    rollouts: tuple[object, ...],
    stages_by_code: dict[str, TodoStageRecord],
) -> tuple[TodoProductInteractionTimelineEvent, ...]:
    rollout_by_id = {rollout.rollout_id: rollout for rollout in rollouts}
    events: list[TodoProductInteractionTimelineEvent] = []
    for adjustment in adjustments:
        source = rollout_by_id.get(adjustment.source_rollout_id)
        failed_stages = (
            [
                stage
                for stage in source.stages
                if stage.status is StatusEnum.ACCEPTANCE_FAILED
            ]
            if source is not None
            else []
        )

        feedback: list[str] = []
        for stage in failed_stages:
            stage_name = _display_stage_name(stage.name, stages_by_code)
            for acceptance in stage.acceptances:
                if acceptance.passed:
                    continue
                detail = _safe_text(
                    acceptance.reason or acceptance.condition,
                    MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
                )
                if detail:
                    feedback.append(f"{stage_name}：{detail}")

        plans: list[str] = []
        for item in adjustment.stage_adjustments:
            plan = _safe_text(
                item.get("adjustment"), MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH
            )
            action = _safe_text(item.get("type"), _MAX_ID_LENGTH)
            stage_code = _safe_text(item.get("stage"), _MAX_ID_LENGTH)
            if not plan or action == AdjustTypeEnum.DO_NOTHING.value:
                continue
            plans.append(f"{_display_stage_name(stage_code, stages_by_code)}：{plan}")
        if not plans and adjustment.message:
            plans.append(adjustment.message)

        stage_names = [
            _display_stage_name(stage.name, stages_by_code)
            for stage in failed_stages
        ]
        subject = "、".join(dict.fromkeys(stage_names)) or "节点"
        description = f"{subject}门禁未通过。"
        if feedback:
            description += "我收到以下反馈：\n" + "\n".join(
                f"- {item}" for item in feedback
            )
        if plans:
            description += "\n\n因此我调整了执行方案：\n" + "\n".join(
                f"- {item}" for item in plans
            )

        events.append(
            TodoProductInteractionTimelineEvent(
                event_id=f"timeline_automatic_adjustment_{adjustment.adjustment_id}",
                todo_id=todo_id,
                event_type=TodoProductInteractionTimelineEventType.AUTOMATIC_ADJUSTMENT,
                occurred_at=adjustment.occurred_at,
                title="自动调整执行方案",
                stage_code=failed_stages[0].name if failed_stages else None,
                stage_name=subject,
                description=description,
                rollout_id=adjustment.target_rollout_id,
            )
        )
    return tuple(events)


def _display_stage_name(
    stage_code: str,
    stages_by_code: dict[str, TodoStageRecord],
) -> str:
    stage = stages_by_code.get(stage_code)
    return stage.stage_name if stage is not None else stage_code or "节点"


def _safe_text(value: object, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:maximum]
