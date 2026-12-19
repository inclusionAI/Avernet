"""Entrypoint for report-only plugins containing strategy.json and skills/main/SKILL.md."""

from avernet_evolution.strategy_sdk import ExitStatus, RunSummary, StrategyContext


class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary:
        if ctx.params.get("agent_backend") != "host":
            raise ValueError("Skill entrypoint requires agent_backend=host")
        result = await ctx.subagents.run(
            skill="main", inputs=ctx.params.get("inputs", {}), files=ctx.params.get("files", {})
        )
        if result.exit_status is not ExitStatus.COMPLETED or not result.text.strip():
            raise RuntimeError("strategy Skill did not complete")
        await ctx.artifacts.put("report.md", result.text.encode())
        return RunSummary(summary="Strategy Skill completed. See report.md.")
