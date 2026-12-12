"""Pre-release smoke strategy: update one existing file, never promote a revision."""

from avernet_evolution.strategy_sdk import Candidate, RunSummary, StrategyContext

TARGET = "persona/SOUL.md"


class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary:
        if ctx.mutation_scope is None or not ctx.mutation_scope.permits(TARGET):
            raise ValueError("SOUL.md is not in the authorized update scope")
        if "candidates@1" not in ctx.granted:
            raise ValueError("candidate submission was not granted")
        original = await ctx.parent.read(TARGET)  # A missing file must not become persona.add.
        if any(line.startswith("# ") and line[2:].strip() for line in original.decode("utf-8").splitlines()):
            return RunSummary(summary="Heading already present; no candidate submitted.")

        workspace = await ctx.workspace.materialise(ctx.parent.id, key="persona-heading")
        await workspace.write(TARGET, b"# Persona\n\n" + original)
        rationale = "Add the missing SOUL.md title without changing its body."
        evidence = (f"eval:{ctx.run_id}_parent",)
        patch = await workspace.to_patch(rationale=rationale, evidence=evidence)
        candidate_id = await ctx.candidates.submit(
            Candidate(patch=patch, rationale=rationale, evidence=evidence)
        )
        return RunSummary(summary=f"Submitted heading candidate {candidate_id}")
