"""Default product runtime G1 hook. Eligibility is never an execution grant."""

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)


class OwnerProductRuntimeAuthorization:
    def check(self, action, context, owner):
        PrincipalRef.from_dict(context.actor.to_dict())
        if action == "report":
            # Internal user reports require the recorded product owner. Bot
            # library callers remain subject to executor/evidence verification.
            if context.actor.principal_type == "human" and context.actor != owner:
                raise Forbidden("product report requires its recorded owner")
            return
        if (
            action == "read"
            and context.source == "product_progress"
            and context.actor.principal_type == "bot"
            and context.accountable_principal_ref == owner
        ):
            # A trusted Bot library caller may load its owner's aggregate for
            # allocation/evidence checks. This does not authorize a report or
            # promote the Bot into its human owner; all writes remain fenced.
            return
        if context.actor != owner:
            raise Forbidden("product operation requires its recorded owner")

    def check_candidate(self, candidate, context, snapshot):
        raise Forbidden(
            "actual candidate participation/resource authority is not configured"
        )
