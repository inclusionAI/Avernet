"""Default product runtime G1 hook; Bot identity validation needs a host port."""

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)


class OwnerProductRuntimeAuthorization:
    """Validate trusted callers independently of product or candidate ownership.

    Delivery/library entrypoints bind trusted actors; repositories retain tenant
    and environment isolation. The hosted implementation validates candidate Bot
    identities, including Bots owned by someone other than the Collet creator.
    """

    def check(self, action, context, owner):
        del action, owner
        PrincipalRef.from_dict(context.actor.to_dict())

    def check_candidate(self, candidate, context, snapshot):
        raise Forbidden(
            "candidate Bot identity validation is not configured"
        )
