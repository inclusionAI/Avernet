"""Project automatic gate-failure replans into Todo Assistant timeline facts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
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
    target_rollout_id: int | None
    occurred_at: str
    message: str
    stage_adjustments: tuple[dict[str, Any], ...]


def automatic_adjustments(
    interactions: tuple[TodoProductInteraction, ...],
    rollouts: tuple[object, ...],
) -> tuple[AutomaticAdjustment, ...]:
    """Project terminal local gate decisions onto the interaction timeline."""

    rollout_positions = {
        rollout.rollout_id: position for position, rollout in enumerate(rollouts)
    }
    result: list[AutomaticAdjustment] = []
    for interaction in interactions:
        if (
            interaction.kind is not TodoProductInteractionKind.GATE_FAILURE
            or interaction.collet_rollout_id is None
            or interaction.response is None
        ):
            continue
        source_position = rollout_positions.get(interaction.collet_rollout_id)
        if source_position is None:
            continue
        target_rollout_id: int | None = None
        if interaction.delivery_state is TodoProductInteractionDeliveryState.SUCCEEDED:
            if source_position + 1 >= len(rollouts):
                continue
            target_rollout_id = rollouts[source_position + 1].rollout_id
        elif not (
            interaction.delivery_state is TodoProductInteractionDeliveryState.FAILED
            and interaction.failure_code == "gate_failure_not_replanned"
            and interaction.response.type
            in {AdjustTypeEnum.DO_NOTHING.value, AdjustTypeEnum.SHUTDOWN.value}
        ):
            continue
        result.append(
            AutomaticAdjustment(
                adjustment_id=interaction.interaction_id,
                source_rollout_id=interaction.collet_rollout_id,
                target_rollout_id=target_rollout_id,
                occurred_at=interaction.updated_at,
                message=_safe_text(
                    interaction.response.message,
                    MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH,
                ),
                stage_adjustments=(),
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

        stage_names = [
            _display_stage_name(stage.name, stages_by_code) for stage in failed_stages
        ]
        subject = "、".join(dict.fromkeys(stage_names)) or "节点"
        plans = [f"{subject}：{adjustment.message}"] if adjustment.message else []
        description = f"{subject}门禁未通过。"
        if feedback:
            description += "我收到以下反馈：\n" + "\n".join(
                f"- {item}" for item in feedback
            )
        if plans and adjustment.target_rollout_id is not None:
            description += "\n\n因此我调整了执行方案：\n" + "\n".join(
                f"- {item}" for item in plans
            )
        elif plans:
            description += "\n\n经过规划，本次未生成新的执行计划：\n" + "\n".join(
                f"- {item}" for item in plans
            )

        events.append(
            TodoProductInteractionTimelineEvent(
                event_id=f"timeline_automatic_adjustment_{adjustment.adjustment_id}",
                todo_id=todo_id,
                event_type=TodoProductInteractionTimelineEventType.AUTOMATIC_ADJUSTMENT,
                occurred_at=adjustment.occurred_at,
                title=(
                    "自动调整执行方案"
                    if adjustment.target_rollout_id is not None
                    else "自动规划结果"
                ),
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
