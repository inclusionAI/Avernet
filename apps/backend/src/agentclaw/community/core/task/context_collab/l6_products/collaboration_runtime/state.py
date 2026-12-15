"""Mutable transaction-local workset, reconstructed from rows and invocation events."""

from dataclasses import dataclass, field
from typing import Callable, Protocol

from ...g1_secure_govern.actor_context import ActorContext


@dataclass
class RuntimeState:
    collet: dict
    snapshot: dict
    rollouts: list[dict]
    stages: list[dict]
    tasks: dict[str, dict]
    dispatches: dict[str, dict]
    invocations: dict[str, dict]
    receipts: dict[str, dict]
    allocate_stage: Callable[[dict], int]
    allocate_rollout: Callable[[dict], int]
    journal: list[dict] = field(default_factory=list)

    def heads(self):
        predecessors = {
            r["predecessor_id"]
            for r in self.rollouts
            if r["predecessor_id"] is not None
        }
        order = {
            r["id"]: r["ordinal"] for r in self.rollouts if r["predecessor_id"] is None
        }
        return sorted(
            (r for r in self.rollouts if r["id"] not in predecessors),
            key=lambda r: order[r["root_rollout_id"]],
        )


class CollaborationStore(Protocol):
    def mutate(
        self,
        collet_id: int,
        actor: ActorContext,
        action: str,
        operation: Callable[[RuntimeState], object],
    ) -> object: ...
    def read(self, collet_id: int, actor: ActorContext) -> RuntimeState: ...
    def pending(self, limit: int) -> list[int]: ...
