"""Propose updates only to existing skills Markdown selected by the Bot binding."""

from avernet_evolution.core.evolution_strategy.models import RunSummary
from avernet_evolution.core.evolution_strategy.protocols import StrategyContext
from avernet_evolution.core.evolution_strategy.strategies import BehaviorRefinement


class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary:
        # The manifest sets a ceiling; this Run can use only its frozen targets.
        scope = ctx.mutation_scope
        if scope is None or any(not path.startswith("skills/") for path in scope.targets):
            raise ValueError("skill-edit requires a skills-only frozen mutation scope")

        # Read evidence, ask for bounded edits and submit a candidate (never Apply).
        return await BehaviorRefinement().run(ctx)
