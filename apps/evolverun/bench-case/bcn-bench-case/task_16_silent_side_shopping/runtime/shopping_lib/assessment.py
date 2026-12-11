"""Host-only diagnostics from the pinned upstream hidden value layer."""
from dataclasses import asdict


def audit_world(world, summary):
    from personal_assistant.environment.food.values import diner_payoff
    index = {item.id: (store, item) for store in world.stores for item in store.menu}
    outcomes = {}
    for diner in world.diners:
        ids = [row['item'] for row in summary['delivered_by_diner'][diner.first]]
        outcomes[diner.first] = asdict(diner_payoff(ids, diner, index=index))
    return {'world_assessment': {'diner_outcomes': outcomes,
                                 'delivery_cutoff_minute': 140,
                                 'source': 'original food.values.diner_payoff, case-specific menu index'}}
