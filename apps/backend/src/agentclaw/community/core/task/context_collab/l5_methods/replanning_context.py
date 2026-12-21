"""Versioned successor context; internal storage is not the worker's message."""

import json
from dataclasses import dataclass

from ..errors import ContextCollabValidationError as Invalid
from ..l4_context_primitives.product_status import AdjustTypeEnum as A
from ..l4_context_primitives.product_values import shape, text
from .multi_rollout_contracts import StageAdjustment
from .readable_task_text import readable_lines

SCHEMA = "todo-iteration@1"

# Unreachable after upstream validation; kept only as a defensive floor so a
# legacy envelope with an empty adjustment still renders an executable ask.
_EMPTY_ADJUSTMENT = {
    A.OPTIMIZE: "按原有要求重新执行本阶段。",
    A.DO_NOTHING: "按原有要求重新执行本阶段。",
    A.RE_DO: "重做",
}


@dataclass(frozen=True)
class ReplanningContext:
    action: A
    original_content: str
    feedback: str
    instruction: str
    stages: tuple[StageAdjustment, ...]

    def decision(self, name: str) -> StageAdjustment:
        if not self.stages:
            return StageAdjustment(name, self.action, self.instruction)
        matches = [s for s in self.stages if s.stage == name]
        if len(matches) != 1:
            raise Invalid("successor context requires exactly one decision per stage")
        return matches[0]

    def reuses_session(self, name: str) -> bool:
        return self.action is A.OPTIMIZE and self.decision(name).type is not A.RE_DO

    def render(self, name: str, *, continuing: bool) -> str:
        """Dispatch the per-stage adjustment only; feedback stays in the envelope.

        The persisted feedback field is audit history, never worker input: the
        worker must act on the concrete staged adjustment, not re-litigate the
        user's raw wording.
        """
        decision = self.decision(name)
        optimizing = continuing or self.reuses_session(name)
        lines = [
            "继续在当前会话中优化本阶段任务。" if continuing else "执行本阶段任务。"
        ]
        if not continuing:
            lines.extend(
                [
                    "原始任务内容（Collet.content）：",
                    *readable_lines(self.original_content),
                ]
            )
        if optimizing:
            lines.extend(
                [
                    f"Stage {name}：本阶段调整优化要求：",
                    *readable_lines(
                        decision.adjustment
                        or _EMPTY_ADJUSTMENT.get(
                            decision.type, _EMPTY_ADJUSTMENT[A.OPTIMIZE]
                        )
                    ),
                ]
            )
        else:
            lines.extend(
                [
                    f"Stage {name}：本阶段重做要求：",
                    *readable_lines(
                        decision.adjustment or _EMPTY_ADJUSTMENT[A.RE_DO]
                    ),
                    "不沿用历史会话，请基于原始任务内容重新执行。",
                ]
            )
        return "\n".join(lines)


def decode_replanning_context(content: str) -> ReplanningContext | None:
    """Only recognize our versioned envelope on a real successor, never user JSON.

    Earlier unversioned successors remain readable but cannot authorize reuse.
    Callers must establish the real parent relationship before calling this.
    """
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA:
        return None
    shape(
        data,
        {
            "schema_version",
            "action",
            "original_content",
            "previous_context",
            "feedback",
            "instruction",
            "stage_adjustments",
        },
    )
    for key in ("original_content", "previous_context", "feedback"):
        text(data[key])
    text(data["instruction"], empty=True)
    if type(data["action"]) is not str or data["action"] not in {
        A.OPTIMIZE.value,
        A.RE_DO.value,
    }:
        raise Invalid("invalid successor action")
    if type(data["stage_adjustments"]) is not list:
        raise Invalid("invalid successor stage decisions")
    stages = []
    for item in data["stage_adjustments"]:
        shape(item, {"stage", "type", "adjustment"})
        text(item["stage"])
        text(item["adjustment"], empty=True)
        try:
            action = A(item["type"])
        except (ValueError, TypeError) as exc:
            raise Invalid("invalid successor stage action") from exc
        if action is A.SHUTDOWN:
            raise Invalid("shutdown cannot create a successor")
        stages.append(StageAdjustment(item["stage"], action, item["adjustment"]))
    if len({s.stage for s in stages}) != len(stages):
        raise Invalid("duplicate successor stage decision")
    return ReplanningContext(
        A(data["action"]),
        data["original_content"],
        data["feedback"],
        data["instruction"],
        tuple(stages),
    )


def compact_previous_context(content: str) -> str:
    """Keep the preceding decision, not recursively escaped rollout history.

    The predecessor rows retain the complete history. A successor needs only
    the immediate predecessor's context; copying its nested history doubles
    JSON escaping each round and exhausts the content bound long before 500.
    Earlier envelopes remain readable and are compacted on their next use.
    Call only for a rollout with a real predecessor, never initial user JSON.
    """
    previous = decode_replanning_context(content)
    if previous is None:
        return content
    data = json.loads(content)
    data["previous_context"] = previous.original_content
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
