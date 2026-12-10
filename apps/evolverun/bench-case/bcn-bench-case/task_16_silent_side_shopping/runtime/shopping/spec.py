"""Explicit immutable per-case configuration passed only by composition roots."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ShoppingSpec:
    scenario: str
    seed_key: str
    epoch: int
    seats: dict[str, str]
    # None retains the upstream cart-creator authority, used by silent-side.
    creator: str | None
    cap_cents: int
    organization: str
