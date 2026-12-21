"""Minimal skill handoffs and strictly validated per-stage plan decisions."""

from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, ValidationError

from agentclaw.community.core.task.domain.json_extract import extract_json
from agentclaw.community.log import get_logger

from ..errors import ContextCollabValidationError as Invalid
from ..l4_context_primitives.product_status import AdjustTypeEnum as A, StatusEnum as S
from ..l4_context_primitives.product_values import text
from .feedback_shutdown import require_shutdown_request
from .multi_rollout_contracts import AdjustmentProposal, StageAdjustment, StagePatch
from .rollout_contracts import RuntimeSnapshot

logger = get_logger()

SCHEMA = "todo-replan@1"
Action = Literal["DO_NOTHING", "OPTIMIZE", "RE_DO", "SHUTDOWN"]
ACTION_PRIORITY = (A.DO_NOTHING, A.RE_DO, A.OPTIMIZE, A.SHUTDOWN)


class _StageDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    stage: str
    action: Action
    adjustment: str


class _ReplanDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["todo-replan@1"]
    action: Action
    reason: str
    adjustment: str
    stages: list[_StageDecision]


def render_replanning_request(snapshot: RuntimeSnapshot, feedback: str) -> str:
    """Render the first planner handoff without embedding runtime history."""
    return (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={snapshot.collet.id}，任务描述={snapshot.collet.content}\n"
        f"用户互动信息: {feedback}"
    )


def parse_replanning_result(
    run: dict, snapshot: RuntimeSnapshot, *, feedback: str
) -> AdjustmentProposal:
    """Validate the whole decision before promoting any Bot output to plan edits."""
    if type(run) is not dict:
        raise Invalid("replanning Bot returned an invalid run result")
    if run.get("status") and str(run["status"]).upper() != "COMPLETED":
        raise Invalid("replanning Bot run did not complete successfully")
    result = run.get("result")
    content = result.get("content") if isinstance(result, dict) else result
    if content is None or (isinstance(content, str) and not content.strip()):
        # A completed run without result content is a distinct, countable
        # provider failure class: never log or embed the missing payload.
        raise Invalid(
            "replanning Bot did not return a valid todo-replan@1 decision"
            " (run completed without result content)"
        ) from None
    try:
        decision = _ReplanDecision.model_validate(extract_json(content))
    except (TypeError, ValueError, ValidationError):
        raise Invalid(
            "replanning Bot did not return a valid todo-replan@1 decision"
            " (result content did not match the todo-replan@1 schema)"
        ) from None
    text(decision.reason, maximum=8192)
    action = A(decision.action)
    _validate_adjustment(action, decision.adjustment)
    by_name = {
        item.stage: StageAdjustment(item.stage, A(item.action), item.adjustment)
        for item in decision.stages
    }
    if len(by_name) != len(decision.stages) or set(by_name) != {
        spec.name for spec in snapshot.specs
    }:
        raise Invalid(
            "replanning decision must cover every existing stage exactly once"
        )
    stages = tuple(by_name[spec.name] for spec in snapshot.specs)
    for stage in stages:
        _validate_adjustment(stage.type, stage.adjustment)
    require_shutdown_request(action, stages, feedback=feedback)
    if action in {A.OPTIMIZE, A.RE_DO}:
        stages, _repairs = repair_stage_cascade(snapshot, stages)
        if _repairs:
            action = next(
                a for a in reversed(ACTION_PRIORITY) if any(s.type is a for s in stages)
            )
    validate_stage_adjustments(snapshot, action, stages)
    conclusion = {
        A.DO_NOTHING: "无需调整，保持当前方案。",
        A.OPTIMIZE: "需要调整，将优化现有方案。",
        A.RE_DO: "需要调整，将重新执行。",
        A.SHUTDOWN: "停止任务。",
    }[action]
    plan = " ".join(decision.adjustment.split()) or "保持当前方案。"
    reason = " ".join(decision.reason.split())
    message = (
        "我已经收到你的互动反馈，针对当前任务，作出如下决策:\n"
        f"结论：{conclusion}\n方案：{plan}\n原因：{reason}"
    )
    text(message, maximum=8192)
    # SHUTDOWN dominates the entire frozen workflow: never submit its lower-
    # priority suggestions as executable edits or start a successor.
    patches, rerun = (), ()
    if action in {A.OPTIMIZE, A.RE_DO}:
        patches = tuple(
            StagePatch(stage.stage, stage.adjustment)
            for stage in stages
            if stage.type is A.OPTIMIZE
        )
        rerun = tuple(
            stage.stage for stage in stages if stage.type in {A.OPTIMIZE, A.RE_DO}
        )
    return AdjustmentProposal(action, message, patches, rerun, stage_adjustments=stages)


def _validate_adjustment(action: A, instruction: str) -> None:
    text(instruction, empty=action is A.DO_NOTHING, maximum=8192)
    if action is A.DO_NOTHING and instruction:
        raise Invalid("a DO_NOTHING decision must have an empty adjustment")


def validate_stage_adjustments(
    snapshot: RuntimeSnapshot, action: A, stages: tuple[StageAdjustment, ...]
) -> None:
    """Validate complete four-way intent before committing runtime side effects."""
    if type(stages) is not tuple or any(
        type(stage) is not StageAdjustment
        or type(stage.stage) is not str
        or type(stage.type) is not A
        for stage in stages
    ):
        raise Invalid("immutable typed stage adjustments required")
    names = [stage.stage for stage in stages]
    if len(set(names)) != len(names) or set(names) != {
        spec.name for spec in snapshot.specs
    }:
        raise Invalid(
            "replanning decision must cover every existing stage exactly once"
        )
    for stage in stages:
        _validate_adjustment(stage.type, stage.adjustment)
    expected = next(
        a for a in reversed(ACTION_PRIORITY) if any(s.type is a for s in stages)
    )
    if action is not expected:
        raise Invalid("overall and per-stage replanning actions disagree")


class CascadeRepair(NamedTuple):
    stage: str
    source: A
    target: A
    cause: Literal["cascade", "carry_unavailable"]


_RANK = {A.DO_NOTHING: 0, A.OPTIMIZE: 1, A.RE_DO: 2}
_BY_RANK = (A.DO_NOTHING, A.OPTIMIZE, A.RE_DO)
_CASCADE_TEXT = {
    A.OPTIMIZE: "根据前序依赖的变化调整当前执行和结果",
    A.RE_DO: "重做",
}


def repair_stage_cascade(
    snapshot: RuntimeSnapshot, stages: tuple[StageAdjustment, ...]
) -> tuple[tuple[StageAdjustment, ...], tuple[CascadeRepair, ...]]:
    """Promote planner decisions no downstream stage can honour below stronger upstreams."""
    carryable = {
        stage.name
        for stage in snapshot.current().stages
        if stage.status is S.ACCEPTANCE_SUCCEED
    }
    by_name = {stage.stage: stage for stage in stages}
    depends_on = {spec.name: spec.depends_on for spec in snapshot.specs}
    required: dict[str, A] = {}
    replaced: dict[str, StageAdjustment] = {}
    repairs: list[CascadeRepair] = []
    for name in _stage_order(snapshot):
        stage = by_name.get(name)
        # SHUTDOWN ends the whole workflow and never cascades a strength;
        # an adjustment-less spec name simply has nothing to repair.
        if stage is None or stage.type is A.SHUTDOWN:
            continue
        floor = (
            A.RE_DO
            if stage.type is A.DO_NOTHING and name not in carryable
            else stage.type
        )
        rank = _RANK[floor]
        for upstream in depends_on[name]:
            passed = required.get(upstream)
            if passed in _RANK:
                rank = max(rank, _RANK[passed])
        target = _BY_RANK[rank]
        required[name] = target
        if target is stage.type:
            continue
        cause = "carry_unavailable" if floor is not stage.type else "cascade"
        # Escalate execution strength, not the requested business change.
        adjustment = stage.adjustment or _CASCADE_TEXT[target]
        replaced[name] = StageAdjustment(name, target, adjustment)
        repairs.append(CascadeRepair(name, stage.type, target, cause))
        logger.info(
            "CONTEXT_COLLAB， product.interactive.cascade_repaired"
            " collet_id=%d rollout_id=%d stage=%s from=%s to=%s cause=%s",
            snapshot.collet.id,
            snapshot.current_rollout_id,
            name,
            stage.type.value,
            target.value,
            cause,
        )
    if not repairs:
        return stages, ()
    return tuple(replaced.get(stage.stage, stage) for stage in stages), tuple(repairs)


def _stage_order(snapshot: RuntimeSnapshot) -> list[str]:
    """Kahn topological order; compiled specs are validated, cycles still fail closed."""
    pending = {spec.name: set(spec.depends_on) for spec in snapshot.specs}
    order: list[str] = []
    while pending:
        ready = [name for name, deps in pending.items() if not deps]
        if not ready:
            raise Invalid("stage dependencies form a cycle")
        for name in ready:
            del pending[name]
        for deps in pending.values():
            deps.difference_update(ready)
        order.extend(ready)
    return order
