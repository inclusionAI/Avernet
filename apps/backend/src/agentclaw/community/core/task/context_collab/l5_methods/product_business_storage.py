"""Business-only read contract for the five-table product storage."""

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from .collet_rollout import ColletRollout
from .rollout_contracts import CurrentColletView, SessionRoute


@dataclass(frozen=True)
class ProductBusinessHistory:
    collet: Collet
    owner: PrincipalRef
    current_rollout_id: int
    rollouts: tuple[ColletRollout, ...]
    # Explicit predecessor relationships, not guessed from increasing IDs.
    predecessors: dict[int, int]
    # Existing L4 context_version is the serial runtime CAS revision.
    revision: int = 1
    # Durable stop fact in the Event journal; aggregate readers project RUN_FAILED.
    stopped: bool = False
    # Actual provider message identities recovered from dispatch audit facts.
    provider_run_ids: dict[int, str] = field(default_factory=dict)
    # Persisted provider ownership is independent of the Collet creator.
    provider_routes: dict[int, SessionRoute] = field(default_factory=dict)


@runtime_checkable
class ProductBusinessReader(Protocol):
    def get_collet(
        self, collet_id: int, context: ActorContext
    ) -> ProductBusinessHistory: ...
    def get_current_collet(
        self, collet_id: int, context: ActorContext
    ) -> CurrentColletView: ...
    def locate(
        self, identity: int, kind: str, context: ActorContext
    ) -> ProductBusinessHistory: ...
