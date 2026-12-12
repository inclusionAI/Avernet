"""Load the pinned image's strategy inside the sandbox only."""

import importlib
import inspect
from collections.abc import Callable
from dataclasses import dataclass

from ..core.evolution_strategy.image_manifest import StrategyImageManifest
from ..strategy_sdk import EvolutionStrategy, RunSummary, StrategyContext


@dataclass
class _ImageStrategy:
    plugin: EvolutionStrategy

    async def run(self, ctx: StrategyContext) -> RunSummary:
        summary = await self.plugin.run(ctx)
        if not isinstance(summary, RunSummary):
            raise TypeError("image strategy run(ctx) must return RunSummary")
        return summary


def image_strategy(manifest: StrategyImageManifest) -> dict[str, Callable[[], EvolutionStrategy]]:
    # Worker selects by the claimed ref first. Never import a class named by an HTTP request.
    def factory() -> EvolutionStrategy:
        module, name = manifest.entrypoint.split(":")
        cls = getattr(importlib.import_module(module), name)
        if not inspect.isclass(cls) or not inspect.iscoroutinefunction(getattr(cls, "run", None)):
            raise ValueError("strategy entrypoint must be a class with async run(ctx)")
        return _ImageStrategy(cls())

    return {manifest.ref: factory}
