"""Explicit, closed case configuration; independent of models and credentials."""
from dataclasses import dataclass

ROLES = {'owner_201': 201, 'owner_202': 202, 'owner_203': 203, 'owner_204': 204}


@dataclass(frozen=True)
class ReleaseSpec:
    scenario: str
    epoch: int

    def __post_init__(self):
        if self.scenario not in ('oversub', 'volunteer_p1') or self.epoch < 1:
            raise ValueError('Unsupported frozen release scenario')
