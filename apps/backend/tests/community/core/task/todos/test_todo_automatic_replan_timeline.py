from __future__ import annotations

import asyncio
from dataclasses import replace

from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionResponse,
)
from tests.community.core.task.todos.test_todo_product_interaction_service import (
    NOW,
    _ProductProfiles,
    _Repository,
    _rollout,
    _service,
)


def test_automatic_gate_replan_creates_assistant_session_for_successor_rollout() -> (
    None
):
    source = _rollout(501)
    failed_stage = replace(
        source.stages[0],
        status=StatusEnum.ACCEPTANCE_FAILED,
        acceptances=[
            AcceptanceResult(
                "空值场景通过",
                False,
                "空值场景未处理且缺少相关单测",
            )
        ],
    )
    source = replace(
        source,
        stages=[failed_stage],
        status=StatusEnum.ACCEPTANCE_FAILED,
    )
    target = _rollout(502)
    interaction = TodoProductInteraction(
        interaction_id="gate_failure:todo_1:1001",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.GATE_FAILURE,
        actor_id="todo_assistant",
        actor_name="待办助手",
        request_message="需求分析门禁未通过，我收到了以下反馈：空值场景未处理",
        delivery_state=TodoProductInteractionDeliveryState.SUCCEEDED,
        product_collet_id=22,
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
        collet_rollout_id=501,
        expected_revision=7,
        response=TodoProductInteractionResponse(
            type="OPTIMIZE",
            message="修复空值问题并补充测试",
        ),
    )
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(rollouts=(source, target)),
        repository=_Repository({interaction.interaction_id: interaction}),
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    assert [session.speaker.value for session in result.timeline.sessions] == [
        "todo_assistant",
        "todo_assistant",
    ]
    automatic_session = result.timeline.sessions[1]
    assert automatic_session.session_id == (
        "timeline_session_automatic_gate_failure:todo_1:1001"
    )
    assert automatic_session.interaction_ids == ("gate_failure:todo_1:1001",)
    assert automatic_session.event_ids[0] == (
        "timeline_automatic_adjustment_gate_failure:todo_1:1001"
    )
    assert set(automatic_session.event_ids[1:]) == {
        "timeline_stage_502_1002",
        "timeline_progress_step_1002",
        "timeline_artifact_502_1002_1",
    }
    automatic_event = next(
        event
        for event in result.timeline.events
        if event.event_type.value == "automatic_adjustment"
    )
    assert automatic_event.rollout_id == 502
    assert automatic_event.trigger_interaction_id is None
    assert "需求分析门禁未通过" in (automatic_event.description or "")
    assert "需求分析：空值场景未处理且缺少相关单测" in (
        automatic_event.description or ""
    )
    assert "需求分析：修复空值问题并补充测试" in (automatic_event.description or "")


def test_gate_no_replan_creates_merged_assistant_session_without_execution() -> None:
    source = _rollout(601)
    failed_stage = replace(
        source.stages[0],
        status=StatusEnum.ACCEPTANCE_FAILED,
        acceptances=[AcceptanceResult("门禁检查", False, "本轮预期不通过门禁")],
    )
    source = replace(
        source,
        stages=[failed_stage],
        status=StatusEnum.ACCEPTANCE_FAILED,
    )
    interaction = TodoProductInteraction(
        interaction_id="gate_failure:todo_1:1001",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.GATE_FAILURE,
        actor_id="todo_assistant",
        actor_name="待办助手",
        request_message="需求分析门禁未通过",
        delivery_state=TodoProductInteractionDeliveryState.FAILED,
        product_collet_id=22,
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
        collet_rollout_id=601,
        expected_revision=7,
        response=TodoProductInteractionResponse(
            type="DO_NOTHING",
            message="无需调整，保持当前方案",
        ),
        failure_code="gate_failure_not_replanned",
    )
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(rollouts=(source,)),
        repository=_Repository({interaction.interaction_id: interaction}),
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_1", actor_id="human_1", page=1, page_size=20
        )
    )

    assert [session.speaker.value for session in result.timeline.sessions] == [
        "todo_assistant",
        "todo_assistant",
    ]
    automatic_session = result.timeline.sessions[1]
    assert automatic_session.interaction_ids == (interaction.interaction_id,)
    assert automatic_session.event_ids == (
        "timeline_automatic_adjustment_gate_failure:todo_1:1001",
    )
    automatic_event = next(
        event
        for event in result.timeline.events
        if event.event_type.value == "automatic_adjustment"
    )
    assert automatic_event.rollout_id is None
    assert "需求分析门禁未通过" in (automatic_event.description or "")
    assert "需求分析：本轮预期不通过门禁" in (automatic_event.description or "")
    assert "经过规划，本次未生成新的执行计划" in (automatic_event.description or "")
    assert "需求分析：无需调整，保持当前方案" in (automatic_event.description or "")
