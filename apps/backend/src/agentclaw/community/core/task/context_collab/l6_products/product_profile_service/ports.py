"""Narrow Profile storage seam; execution consumes only the lower RolloutRepository."""

from abc import abstractmethod
from typing import Protocol, runtime_checkable
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CurrentColletView,
    RolloutRepository,
    RuntimeSnapshot,
)
from ...l5_methods.multi_rollout_contracts import MultiRolloutSetup

from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_record import (
    ProductProfileRecord,
)
from agentclaw.community.core.task.context_collab.l6_products.contracts import (
    MethodCompositionTemplate,
)


@runtime_checkable
class ProductProfileRepository(RolloutRepository, Protocol):
    def get_current_collet(self, collet_id: int) -> CurrentColletView: ...
    def get_profile(self, profile_id: int) -> tuple[ProductProfile, PrincipalRef]: ...
    def get_profile_by_name(self, name: str) -> ProductProfile | None: ...
    def create_profile(
        self,
        name: str,
        composition: MethodCompositionTemplate,
        stages: str,
        context: ActorContext,
        request_id: str,
    ) -> ProductProfile: ...
    def update_profile(
        self,
        profile_id: int,
        composition: MethodCompositionTemplate,
        context: ActorContext,
        *,
        name: str | None = None,
        description: str | None = None,
        stages: str | None = None,
        status: ProductProfileStatus | None = None,
    ) -> ProductProfileRecord: ...
    def create_collet(
        self,
        profile: ProductProfile,
        content: str,
        context: ActorContext,
        request_id: str,
        *,
        multi_setup: MultiRolloutSetup | None = None,
        plan_contents: tuple[str, ...] | None = None,
    ) -> RuntimeSnapshot: ...


class ProductInteractionActivity(Protocol):
    """Durably note human input before planning; replays keep the first timestamp.

    This audit is not a transition or successful-operation receipt. It retains
    activity on proposal failure, without advancing the runtime CAS revision.
    Automated callers must not be recorded as human messages.
    """

    def record(
        self,
        collet_id: int,
        rollout_id: int,
        request_id: str,
        content: str,
        context: ActorContext,
    ) -> None: ...


@runtime_checkable
class ProductProfileConfigRepository(Protocol):
    """Human-only cross-scope legacy-config writes; reject non-legacy engines."""

    @abstractmethod
    def replace_config(
        self, profile_id: int, config: str, context: ActorContext
    ) -> None: ...
