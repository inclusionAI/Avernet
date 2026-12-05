from avernet_evolution.core.evolution_strategy.models import RunSummary


class Strategy:
    async def run(self, ctx):
        return RunSummary(summary="hello from a registered strategy")
