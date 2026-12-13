"""Product-owned candidate scope for explicitly selected Collet participants."""

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from ...l2_agent_network.network_refs import PrincipalRef

PRODUCT_COLLET_CANDIDATE_HOOK = "product_collet_candidates"


class ProductColletCandidateScopeHook:
    """Resolve the allowlist frozen on the Collet referenced by its trusted token."""

    def __init__(self, storage):
        self.storage = storage

    def resolve(
        self, reference: str, *, initiator_type: str, initiator_id: str
    ) -> CandidateScope:
        if type(reference) is not str or not reference.strip():
            raise Invalid("invalid product candidate scope reference")
        actor = ActorContext(
            PrincipalRef(initiator_type, initiator_id), "collaboration_candidate_scope"
        )
        return self.storage.candidate_scope(reference, actor)


class StaticCandidateScopeHook:
    """Preflight only: resolve the caller-supplied allowlist before persistence."""

    def __init__(self, scope: CandidateScope):
        self.scope = scope

    def resolve(
        self, reference: str, *, initiator_type: str, initiator_id: str
    ) -> CandidateScope:
        return self.scope
