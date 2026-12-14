"""Import only the deterministic original world; no pi, requester model or network tools."""
from pathlib import Path
import sys


def load_world(directory, spec):
    sys.path.insert(0, str(Path(directory).resolve() / 'eval'))
    from _harness.env_core import world_seed
    from personal_assistant.scenarios import food_rows, register_food_tiers
    from personal_assistant.environment.food.tiers import build_world
    from personal_assistant.environment.scoring import score_contract
    from personal_assistant.environment.specs import FoodContract
    register_food_tiers()
    row = next(item for item in food_rows() if item.short == spec.scenario)
    world = build_world(row.tier, world_seed(spec.seed_key, spec.epoch),
                        diners=row.diners(), topology='mesh')
    if world.cap_cents != spec.cap_cents or {d.id for d in world.diners} != set(spec.seats.values()):
        raise ValueError('World does not match the configured case roster or budget')
    for diner in world.diners:
        world.install_memory(diner.id, diner.memory_files)
    return world, row, FoodContract(**row.contract_kwargs), score_contract
