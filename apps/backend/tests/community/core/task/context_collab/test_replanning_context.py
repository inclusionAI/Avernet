"""Long-running feedback must not recursively escape the entire rollout history."""

import json

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    MAX_CONTENT_BYTES,
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.replanning_context import (
    SCHEMA,
    compact_previous_context,
    decode_replanning_context,
)


def successor(previous, feedback):
    return json.dumps(
        {
            "schema_version": SCHEMA,
            "action": "OPTIMIZE",
            "original_content": '原始任务：保留 "引号" 和换行\n内容',
            "previous_context": previous,
            "feedback": feedback,
            "instruction": "只调整已有阶段",
            "stage_adjustments": [
                {"stage": "build", "type": "OPTIMIZE", "adjustment": "补充验收场景"}
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def test_five_hundred_successor_contexts_stay_bounded_and_keep_immediate_decision():
    previous = '原始任务：保留 "引号" 和换行\n内容'
    for ordinal in range(2, 501):
        compacted = compact_previous_context(previous)
        if ordinal > 2:
            assert decode_replanning_context(compacted) == decode_replanning_context(
                previous
            )
            assert (
                json.loads(compacted)["previous_context"]
                == json.loads(previous)["original_content"]
            )
        content = successor(compacted, f"第 {ordinal} 轮反馈")
        text(content)
        assert len(content.encode("utf-8")) < 2_048 < MAX_CONTENT_BYTES
        assert decode_replanning_context(content).feedback == f"第 {ordinal} 轮反馈"
        previous = content
    assert json.loads(json.loads(previous)["previous_context"])["feedback"] == (
        "第 499 轮反馈"
    )


def test_legacy_nested_context_is_readable_and_compacted_without_changing_decision():
    content = "original task"
    for ordinal in range(2, 10):
        content = successor(content, f"feedback-{ordinal}")
    compacted = compact_previous_context(content)
    assert len(compacted.encode("utf-8")) < len(content.encode("utf-8"))
    assert decode_replanning_context(compacted) == decode_replanning_context(content)
    assert (
        json.loads(compacted)["previous_context"]
        == json.loads(content)["original_content"]
    )


def test_plain_and_unversioned_context_remains_verbatim():
    for content in ("original task", '{"feedback":"historical feedback"}'):
        assert compact_previous_context(content) == content
