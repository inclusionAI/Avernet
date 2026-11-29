"""Default product runtime G1 hook. Eligibility is never an execution grant."""

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)


class OwnerProductRuntimeAuthorization:
    """Legacy-named G1 hook: validate callers without requiring product ownership.

    Delivery/library entrypoints bind trusted actors; repositories retain tenant
    and environment isolation. Candidate participation/resource grants are a
    separate concern and are still checked at dispatch.
    """

    def check(self, action, context, owner):
        del action, owner
        PrincipalRef.from_dict(context.actor.to_dict())

    def check_candidate(self, candidate, context, snapshot):
        raise Forbidden(
            "actual candidate participation/resource authority is not configured"
        )
