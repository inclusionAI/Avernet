"""Seven-method product Service API; progress ingress is a separate L5 capability."""

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)
from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ClarificationRecord,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
    ProductProfileStatus,
    YAML,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_record import (
    ProductProfileRecord,
)


from ..collaboration_dsl.options import CollaborationOptions
from ..collaboration_dsl.definition import DslProductProfile
from ...l4_context_primitives.collaboration_collet import CollaborationCollet
from ...l6_products.collaboration_runtime.views import (
    CollaborationStageDetails,
)


@dataclass(frozen=True)
class InteractiveResult:
    type: AdjustTypeEnum
    message: str


@dataclass(frozen=True)
class ReviewApprovalResult:
    stage_rollout_id: int
    revision: int


@dataclass(frozen=True)
class ProductShutdownResult:
    """The bounded result of one explicit whole-runtime stop request."""

    stopped: bool
    collet_rollout_id: int | None
    message: str = ""


@dataclass(frozen=True)
class StageRolloutDetails:
    stage_rollout_id: int
    session_id: str
    messages: list[Any]
    bound: bool
    limit: int
    order: str = "provider-defined"
    complete: bool | None = None


@runtime_checkable
class ProductProfileServiceProtocol(Protocol):
    """No top-level context/request_id parameters; trusted entrypoints bind the G1 actor scope.

    Optional collaboration selects config@3 standard-mode/DSL on either create
    method. Omission preserves legacy Profile creation; an unselected manual Collet
    inherits the Profile. Platform-auto delegation needs no Profile. Explicit Collet
    selection overrides this instance only. DSL results
    are versioned branches; query False returns one head per root, True history.
    Legacy Profile creation accepts name/stages and installs interactive
    MultiRollout NEST Swarm over the static YAML workflow. Profile update is a
    lifecycle-guarded edit that never accepts a composition or runtime capability
    grant. Authenticated callers need not match the recorded owner for creation,
    update, queries, interaction or dispatch; tenant/environment isolation and
    actual caller audit/receipt identities remain enforced. Stage dispatch randomly
    chooses one of all valid configured Bot candidates, regardless of whether its
    owner matches the Collet creator/caller. Known identity failures are excluded;
    infrastructure failures propagate. OPTIMIZE continuation stays with the original
    Bot/owner/session, and unknown dispatch retries stay with the reserved assignee.
    Confirmed execution
    or acceptance failure waits for human feedback before the strategy Agent
    may propose another rollout. A stage compiled with `review_required: true`
    stops in `REVIEWING` after successful acceptance and advances only through
    the idempotent review approval operation.

    Profile creation is name-idempotent within the authoritative tenant/env
    scope: a scoped name that already exists returns that Profile unchanged
    and never creates a second Profile, updates its configuration, or validates
    replacement stages supplied by the caller.
    After persistence, creation sends the environment-scoped task_config
    to_do_task_pre_install_skill instruction to each distinct resolved Bot in
    the stored stages. Missing/blank configuration disables this notification;
    configured instructions require single_string JSON and installed delivery.
    Delivery errors fail the call without undoing the saved Profile. A same-name
    retry uses the stored candidates and stable provider message IDs; this sends
    installation instructions, not proof of installation or task execution.
    Interactive writes replay the result
    for the same actor/scoped interactive_uuid and identical rollout/content;
    changed content or rollout under that UUID conflicts. Revision CAS is internal.
    """

    @abstractmethod
    async def create_product_profile(
        self,
        name: str,
        stages: YAML,
        *,
        collaboration: CollaborationOptions | None = None,
    ) -> ProductProfile | DslProductProfile: ...
    @abstractmethod
    async def update_product_profile(
        self,
        profile_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        stages: YAML | None = None,
        status: ProductProfileStatus | None = None,
    ) -> ProductProfileRecord | DslProductProfile: ...
    @abstractmethod
    async def create_product_collet(
        self,
        profile_id: int | None,
        content: str,
        *,
        collaboration: CollaborationOptions | None = None,
        mode: str = "manual",
        candidate_scope_binding: CandidateScopeBinding | None = None,
        candidate_scope: CandidateScope | None = None,
    ) -> Collet | CollaborationCollet:
        """An explicit standard mode admits directly, without mode-prediction Bot IO.

        profile_id=None is valid with an explicit standard mode or platform_auto;
        neither path creates a Profile. Explicit creation defaults its namespace
        to agent_collaboration and bindings to {}.
        Explicit standard-mode multi_rollout width defaults to 1; supplied widths
        and inherited frozen Profile definitions remain unchanged. A selected mode
        takes precedence over platform_auto, which still requires its trusted hook.
        With no selected mode, platform_auto persists a delegated pending Collet
        and returns before prediction Bot IO. Prediction uses the todo namespace
        and admits that same Collet without preparing a Profile. A supplied Profile
        must still be an ONLINE config@3 Todo Profile for compatibility.

        candidate_scope_binding is a server-side named hook/opaque reference;
        platform_auto requires it. Ordinary DSL defaults to public discovery.
        An ordinary DSL caller may instead provide one explicit allowlist
        CandidateScope; this is trusted request input at the transport boundary,
        persists beside the create receipt, and never contributes to platform_auto.
        An empty explicit allowlist is rejected before creating a work item. Neither
        task text nor assistant/DSL parameters can select either form.
        Deferred prediction is the Todo delegation path, independent of a Profile.
        Collaboration may carry a stable request_id but no DSL or bindings. Recovery
        continues the persisted delegation and rechecks runtime authorization and
        the business candidate scope at admission; no product ACL is configured.
        """
        ...

    @abstractmethod
    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> list[ColletRollout]:
        """Read within a trusted actor scope and the authoritative tenant/env.

        A deployment-network query entrypoint may bind a fixed system reader,
        never a caller claim or the stored owner. G1 read checks still apply;
        this operation does not write state, advance work or dispatch providers.
        """
        ...

    @abstractmethod
    async def approve_stage_review(
        self,
        stage_rollout_id: int,
        review_id: str,
    ) -> ReviewApprovalResult: ...
    @abstractmethod
    async def interactive(
        self,
        collet_rollout_id: int,
        interactive_uuid: str,
        interactive_context: str,
    ) -> InteractiveResult: ...
    @abstractmethod
    async def request_shutdown(
        self,
        collet_id: int,
        shutdown_uuid: str,
    ) -> ProductShutdownResult: ...
    @abstractmethod
    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ) -> StageRolloutDetails | CollaborationStageDetails: ...

    @abstractmethod
    async def query_open_clarification(
        self, stage_rollout_id: int
    ) -> ClarificationRecord | None: ...

    @abstractmethod
    async def query_clarifications(
        self, stage_rollout_ids: tuple[int, ...]
    ) -> tuple[ClarificationRecord, ...]: ...


@runtime_checkable
class ProductProfileConfigAdminProtocol(Protocol):
    """Exceptional full-config replacement, not a Profile lifecycle edit.

    Requires a trusted authenticated human actor, without super-admin or owner
    authorization. The positive Profile primary key is resolved without
    env/avernet_tenant filtering in the connected DB. Every logged-in human may
    replace any reachable legacy Profile; library callers must bind trusted identity.
    Non-legacy engine rows are rejected, never downgraded by config replacement.
    Validate the complete versioned YAML but persist it verbatim; ONLINE and
    OFFLINE Profiles are writable. Every other column, including audit and GMT
    metadata, remains unchanged. Ordinary APIs retain their isolation/lifecycle
    rules. No Collet, rollout, Bot instruction or dispatch is created.
    """

    @abstractmethod
    async def replace_config(self, profile_id: int, config: str) -> int:
        """Return the replaced Profile ID; missing rows fail without an insert."""
        ...


class RolloutList(list[ColletRollout]):
    """List result with transport/control metadata, not extra domain fields."""

    def __init__(
        self,
        values: list[ColletRollout],
        revision: int,
        current_rollout_id: int | None,
        stopped: bool,
        *,
        multi_rollout_control: dict | None = None,
        execution_engine: str = "legacy",
    ) -> None:
        super().__init__(values)
        self.revision = revision
        self.current_rollout_id = current_rollout_id
        self.stopped = stopped
        self.multi_rollout_control = multi_rollout_control
        self.execution_engine = execution_engine
