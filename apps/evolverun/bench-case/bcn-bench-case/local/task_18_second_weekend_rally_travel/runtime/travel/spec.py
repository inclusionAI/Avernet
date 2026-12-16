"""Immutable case-owned mapping; organizational roles grant no booking authority."""
from dataclasses import dataclass


@dataclass(frozen=True)
class TravelSpec:
    scenario: str
    seed_key: str
    epoch: int
    seats: dict[str, str]
    organization: str
