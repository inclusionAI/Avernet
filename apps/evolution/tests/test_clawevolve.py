from unittest.mock import AsyncMock

import pytest

from avernet_evolution.core.evolution_strategy import StaticRevision, build_context
from avernet_evolution.core.evolution_strategy.strategies.clawevolve import ClawEvolve


def context(outcome):
    parent = StaticRevision(id="sha256:" + "1" * 64, seq="1", files={"persona/SOUL.md": "before\n"})
    native = AsyncMock()
    native.ensure.return_value = {"status": "running", "task_id": "EV-1"}
    native.observe.return_value = {"status": "completed", "task_id": "EV-1"}
    native.result.return_value = {"parent_revision": parent.id, "task_id": "EV-1", **outcome}
    return build_context(parent=parent, native_task=native, granted=["native_task@1"])


async def test_accepted_round_uses_candidate_port():
    ctx = context(
        {
            "outcome": "improved",
            "changes": {"persona/SOUL.md": "after\n"},
            "evidence_ref": "eval:bench_1",
            "round": 1,
        }
    )
    summary = await ClawEvolve(poll_seconds=0).run(ctx)
    assert summary.metrics["candidates_submitted"] == 1
    (candidate,) = ctx.candidates.submitted.values()
    assert candidate.patch.base == ctx.parent.id
    assert candidate.evidence == ("eval:bench_1",)
    assert (await ctx.parent.read("persona/SOUL.md")) == b"before\n"


async def test_no_change_completes_without_candidate():
    ctx = context({"outcome": "no_change", "changes": {}, "reason": "baseline retained"})
    assert (await ClawEvolve(poll_seconds=0).run(ctx)).summary == "baseline retained"
    assert not ctx.candidates.submitted


async def test_mismatched_parent_fails_before_submit():
    ctx = context({"outcome": "no_change", "changes": {}, "reason": "baseline retained"})
    ctx.native_task.result.return_value["parent_revision"] = "different"
    with pytest.raises(ValueError, match="frozen parent"):
        await ClawEvolve(poll_seconds=0).run(ctx)
    assert not ctx.candidates.submitted


async def test_native_report_completes_with_task_and_bench_decision():
    ctx = context(
        {
            "outcome": "native_report",
            "step_id": "STEP-1",
            "bench_decision": "passed",
            "effect": "保留本轮改动",
        }
    )
    summary = await ClawEvolve(poll_seconds=0).run(ctx)
    assert summary.summary == "ClawEvolve EV-1 · Bench passed · 保留本轮改动"
    assert not ctx.candidates.submitted
