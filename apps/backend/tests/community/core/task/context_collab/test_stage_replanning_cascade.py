"""Dedicated replanning Bot selection, readable handoff and guarded plan parsing."""

from dataclasses import replace

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    StageAdjustment,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CompiledStage,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_replanning import (
    CascadeRepair,
    repair_stage_cascade,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)


from tests.community.core.task.context_collab.stage_replanning_support import (
    decision,
    propose,
    succeeded,
)


def cascade_snapshot(h, statuses, specs):
    """Extend the fixture snapshot to a three-stage dependency shape."""
    stages = [
        StageRollout(
            f"d{index + 1}",
            14 + index,
            status,
            "bot",
            "worker",
            "执行",
            f"session-d{index + 1}",
            [],
            [],
            "",
        )
        for index, status in enumerate(statuses)
    ]
    return replace(
        h.snapshot,
        rollouts=[replace(h.snapshot.current(), stages=stages)],
        specs=specs,
    )


def cascade_chain(h, statuses=(S.ACCEPTANCE_SUCCEED,) * 3):
    return cascade_snapshot(
        h,
        statuses,
        specs=(
            CompiledStage("d1", (AgentRef("bot", "worker"),), (), ("d1",)),
            CompiledStage("d2", (AgentRef("bot", "worker"),), ("d1",), ("d2",)),
            CompiledStage("d3", (AgentRef("bot", "worker"),), ("d2",), ("d3",)),
        ),
    )


def cascade_diamond(h):
    return cascade_snapshot(
        h,
        (S.ACCEPTANCE_SUCCEED,) * 3,
        specs=(
            CompiledStage("d1", (AgentRef("bot", "worker"),), (), ("d1",)),
            CompiledStage("d2", (AgentRef("bot", "worker"),), ("d1",), ("d2",)),
            CompiledStage("d3", (AgentRef("bot", "worker"),), ("d1", "d2"), ("d3",)),
        ),
    )


def cascade_proposal(*actions):
    return tuple(
        StageAdjustment(
            f"d{index + 1}", action, "" if action is A.DO_NOTHING else "阶段说明"
        )
        for index, action in enumerate(actions)
    )


def cascade_log_lines(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if "cascade_repaired" in record.getMessage()
    ]


def test_cascade_repair_promotes_by_rank_and_logs(replanning, caplog):
    import logging

    snapshot = cascade_chain(replanning)
    with caplog.at_level(logging.INFO, logger="start"):
        repaired, repairs = repair_stage_cascade(
            snapshot, cascade_proposal(A.RE_DO, A.DO_NOTHING, A.DO_NOTHING)
        )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.RE_DO, "阶段说明"),
        ("d2", A.RE_DO, "重做"),
        ("d3", A.RE_DO, "重做"),
    ]
    assert repairs == (
        CascadeRepair("d2", A.DO_NOTHING, A.RE_DO, "cascade"),
        CascadeRepair("d3", A.DO_NOTHING, A.RE_DO, "cascade"),
    )
    assert cascade_log_lines(caplog) == [
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d2 from=DO_NOTHING to=RE_DO cause=cascade",
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d3 from=DO_NOTHING to=RE_DO cause=cascade",
    ]


def test_cascade_repair_upstream_optimize_promotes_do_nothing(replanning):
    repaired, repairs = repair_stage_cascade(
        cascade_chain(replanning),
        cascade_proposal(A.OPTIMIZE, A.DO_NOTHING, A.OPTIMIZE),
    )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.OPTIMIZE, "阶段说明"),
        ("d2", A.OPTIMIZE, "根据前序依赖的变化调整当前执行和结果"),
        ("d3", A.OPTIMIZE, "阶段说明"),
    ]
    assert repairs == (CascadeRepair("d2", A.DO_NOTHING, A.OPTIMIZE, "cascade"),)


def test_cascade_repair_diamond_takes_strongest_upstream(replanning):
    repaired, repairs = repair_stage_cascade(
        cascade_diamond(replanning),
        cascade_proposal(A.OPTIMIZE, A.RE_DO, A.DO_NOTHING),
    )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.OPTIMIZE, "阶段说明"),
        ("d2", A.RE_DO, "阶段说明"),
        ("d3", A.RE_DO, "重做"),
    ]
    assert repairs == (CascadeRepair("d3", A.DO_NOTHING, A.RE_DO, "cascade"),)


def test_cascade_repair_compliant_proposal_unchanged(replanning):
    stages = cascade_proposal(A.DO_NOTHING, A.OPTIMIZE, A.RE_DO)
    repaired, repairs = repair_stage_cascade(cascade_chain(replanning), stages)
    assert repaired is stages
    assert repairs == ()


def test_cascade_repair_unavailable_carry_promotes_to_redo(replanning, caplog):
    import logging

    snapshot = cascade_chain(
        replanning,
        statuses=(S.ACCEPTANCE_SUCCEED, S.RUN_FINISHED, S.ACCEPTANCE_SUCCEED),
    )
    with caplog.at_level(logging.INFO, logger="start"):
        repaired, repairs = repair_stage_cascade(
            snapshot, cascade_proposal(A.DO_NOTHING, A.DO_NOTHING, A.DO_NOTHING)
        )
    assert [(s.stage, s.type, s.adjustment) for s in repaired] == [
        ("d1", A.DO_NOTHING, ""),
        ("d2", A.RE_DO, "重做"),
        ("d3", A.RE_DO, "重做"),
    ]
    assert repairs == (
        CascadeRepair("d2", A.DO_NOTHING, A.RE_DO, "carry_unavailable"),
        CascadeRepair("d3", A.DO_NOTHING, A.RE_DO, "cascade"),
    )
    assert cascade_log_lines(caplog) == [
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d2 from=DO_NOTHING to=RE_DO cause=carry_unavailable",
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=d3 from=DO_NOTHING to=RE_DO cause=cascade",
    ]


def test_cascade_repair_cycle_fails_closed(replanning):
    snapshot = replace(
        replanning.snapshot,
        specs=(
            CompiledStage("d1", (AgentRef("bot", "worker"),), ("d2",), ("d1",)),
            CompiledStage("d2", (AgentRef("bot", "worker"),), ("d1",), ("d2",)),
        ),
    )
    with pytest.raises(ContextCollabValidationError, match="form a cycle"):
        repair_stage_cascade(snapshot, cascade_proposal(A.DO_NOTHING, A.DO_NOTHING))


def _validate_derived_projection(snapshot, proposal):
    """Review Focus item 5: patches and rerun must match repaired stages."""
    from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_state import (
        validate_proposal,
    )

    active = proposal.type in {A.OPTIMIZE, A.RE_DO}
    assert [(p.stage, p.instruction) for p in proposal.patches] == [
        (s.stage, s.adjustment)
        for s in proposal.stage_adjustments
        if active and s.type is A.OPTIMIZE
    ]
    assert proposal.rerun == tuple(
        s.stage
        for s in proposal.stage_adjustments
        if active and s.type in {A.OPTIMIZE, A.RE_DO}
    )
    validate_proposal(snapshot, proposal)


@pytest.mark.asyncio
async def test_violating_downstream_do_nothing_is_repaired_into_rerun(
    replanning, caplog
):
    import logging

    h = replanning
    # Both stages are carryable, so build's promotion is a pure dependency
    # cascade forced by the stronger design verdict, not a carry failure.
    succeeded(h)
    payload = decision(A.OPTIMIZE)
    payload["stages"][0].update(action="OPTIMIZE", adjustment="设计需要补充边界")
    payload["stages"][1].update(action="DO_NOTHING", adjustment="")
    with caplog.at_level(logging.INFO, logger="start"):
        proposal = await propose(h, payload, feedback="设计已更新，实现可以照旧吗？")
    assert [(s.stage, s.type, s.adjustment) for s in proposal.stage_adjustments] == [
        ("design", A.OPTIMIZE, "设计需要补充边界"),
        ("build", A.OPTIMIZE, "根据前序依赖的变化调整当前执行和结果"),
    ]
    assert proposal.type is A.OPTIMIZE
    assert proposal.rerun == ("design", "build")
    assert cascade_log_lines(caplog) == [
        "CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=1"
        " rollout_id=3 stage=build from=DO_NOTHING to=OPTIMIZE cause=cascade",
    ]
    _validate_derived_projection(h.snapshot, proposal)


@pytest.mark.asyncio
async def test_repair_recomputes_overall_action_and_conclusion(replanning):
    h = replanning
    # design has not passed acceptance, so its DO_NOTHING verdict cannot be
    # carried forward: it is floored to RE_DO, build cascades to RE_DO, and
    # the planner's overall OPTIMIZE decision is recomputed to re-execute.
    current = h.snapshot.current()
    h.snapshot.rollouts[0] = replace(
        current,
        stages=[replace(current.stages[0], status=S.RUNNING), current.stages[1]],
    )
    proposal = await propose(h, decision(A.OPTIMIZE), feedback="处理一下当前任务")
    assert [(s.stage, s.type, s.adjustment) for s in proposal.stage_adjustments] == [
        ("design", A.RE_DO, "重做"),
        ("build", A.RE_DO, "补齐边界处理与回归用例后重新提交验收"),
    ]
    assert proposal.type is A.RE_DO
    assert "结论：需要调整，将重新执行。" in proposal.message
    assert proposal.rerun == ("design", "build")
    _validate_derived_projection(h.snapshot, proposal)


@pytest.mark.asyncio
async def test_consultation_do_nothing_is_never_repaired(replanning, caplog):
    import logging

    h = replanning
    # build is not carryable here, yet an overall DO_NOTHING consultation must
    # stay inert: no stage may be promoted and nothing may join a rerun.
    with caplog.at_level(logging.INFO, logger="start"):
        proposal = await propose(h, decision(A.DO_NOTHING), feedback="现在进展怎样？")
    assert proposal.type is A.DO_NOTHING
    assert [(s.stage, s.type, s.adjustment) for s in proposal.stage_adjustments] == [
        ("design", A.DO_NOTHING, ""),
        ("build", A.DO_NOTHING, ""),
    ]
    assert cascade_log_lines(caplog) == []
    _validate_derived_projection(h.snapshot, proposal)


def test_cascade_preserves_nonempty_downstream_adjustment(replanning):
    stages = (
        StageAdjustment("d1", A.RE_DO, "重新计算设计"),
        StageAdjustment("d2", A.OPTIMIZE, "增加CSV导出能力"),
        StageAdjustment("d3", A.DO_NOTHING, ""),
    )
    repaired, _ = repair_stage_cascade(cascade_chain(replanning), stages)
    assert repaired == (
        stages[0],
        StageAdjustment("d2", A.RE_DO, "增加CSV导出能力"),
        StageAdjustment("d3", A.RE_DO, "重做"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, adjustment", [("OPTIMIZE", ""), ("DO_NOTHING", "不应存在的要求")]
)
async def test_cascade_cannot_hide_invalid_original_adjustment(
    replanning, action, adjustment
):
    payload = decision()
    payload["stages"][0].update(action="RE_DO", adjustment="重新设计")
    payload["stages"][1].update(action=action, adjustment=adjustment)
    with pytest.raises(ContextCollabValidationError):
        await propose(replanning, payload)
