from avernet_evolution.strategy_sdk import RunSummary, StrategyContext


class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary:
        return RunSummary(summary=f"Hello from strategy run {ctx.run_id}")
