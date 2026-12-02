from __future__ import annotations

import asyncio
from dataclasses import replace

from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from tests.community.core.task.todos.test_todo_product_interaction_service import (
    NOW,
    _ProductProfiles,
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
    service, _repository, _products, _stages, _projection = _service(
        product=_ProductProfiles(
            rollouts=(source, target),
            multi_rollout_control={
                "automatic_adjustments": [
                    {
                        "adjustment_id": "auto-1",
                        "source_rollout_id": 501,
                        "target_rollout_id": 502,
                        "occurred_at": int(NOW.timestamp()) - 60,
                        "message": "修复门禁问题",
                        "stage_adjustments": [
                            {
                                "stage": "stage_1",
                                "type": "OPTIMIZE",
                                "adjustment": "修复空值问题并补充测试",
                            }
                        ],
                    }
                ]
            },
        )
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
    assert automatic_session.session_id == "timeline_session_automatic_auto-1"
    assert automatic_session.interaction_ids == ()
    assert automatic_session.event_ids[0] == "timeline_automatic_adjustment_auto-1"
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
