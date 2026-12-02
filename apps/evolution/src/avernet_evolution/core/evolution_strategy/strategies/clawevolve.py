"""One RSI dispatch drives one native ClawEvolve task via the control plane."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from ..models import Candidate, RunSummary
from ..protocols import StrategyContext

STRATEGY_ID = "clawevolve/bot-evolution"
PARAMS_SCHEMA = {
    "type": "object",
    "properties": {"goal": {"type": "string", "minLength": 1}, "max_rounds": {"const": 1}},
    "required": ["goal"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ClawEvolve:
    poll_seconds: float = 2.0

    async def run(self, ctx: StrategyContext) -> RunSummary:
        native = ctx.native_task
        if native is None or "native_task@1" not in ctx.granted:
            raise PermissionError("native_task@1 was not granted")
        async with asyncio.timeout(ctx.budget.remaining().max_wall_clock_s):
            view = await native.ensure()
            while view["status"] in {"queued", "running", "waiting"}:
                if ctx.cancelled.is_set():
                    raise RuntimeError("ClawEvolve run cancelled")
                await asyncio.sleep(self.poll_seconds)
                view = await native.observe()
            if view["status"] != "completed":
                raise RuntimeError(f"ClawEvolve task ended with status {view['status']}")
            result = await native.result()
        if result["parent_revision"] != ctx.parent.id or result["task_id"] != view["task_id"]:
            raise ValueError("ClawEvolve result does not match the task and frozen parent")
        if result["outcome"] == "native_report":
            message = (
                f"ClawEvolve {result['task_id']} · Bench {result['bench_decision']} · {result['effect']}"
            )
            await ctx.log.info(
                message,
                task_id=result["task_id"],
                step_id=result["step_id"],
                bench_decision=result["bench_decision"],
                effect=result["effect"],
            )
            return RunSummary(message, {"candidates_submitted": 0})
        if result["outcome"] == "no_change" and not result["changes"]:
            return RunSummary(str(result["reason"]), {"candidates_submitted": 0})
        if result["outcome"] != "improved" or not result["changes"]:
            raise ValueError("ClawEvolve result has no accepted persona changes")
        evidence_ref = result["evidence_ref"]
        if not isinstance(evidence_ref, str) or not re.fullmatch(r"eval:[^\s]+", evidence_ref):
            raise ValueError("ClawEvolve result requires Bench evidence")
        ws = await ctx.workspace.materialise(ctx.parent.id, key=f"{ctx.run_id}/clawevolve")
        for path, content in result["changes"].items():
            if not re.fullmatch(r"persona/[A-Za-z0-9_-]+\.md", path) or not isinstance(content, str):
                raise ValueError("unsupported ClawEvolve persona change")
            await ws.write(path, content.encode("utf-8"))
        patch = await ws.to_patch(
            rationale=f"ClawEvolve {result['task_id']} accepted round {result['round']}",
            evidence=(evidence_ref,),
        )
        cid = await ctx.candidates.submit(Candidate(patch, patch.rationale, tuple(patch.evidence)))
        return RunSummary(f"ClawEvolve submitted {cid}", {"candidates_submitted": 1})
