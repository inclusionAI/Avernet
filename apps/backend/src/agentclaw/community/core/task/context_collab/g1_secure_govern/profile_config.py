"""G1 authority for the exceptional, cross-scope Profile config write."""

from agentclaw.community.core.errors import Forbidden

from .actor_context import ActorContext


def require_profile_config_actor(context: ActorContext) -> None:
    """Require a trusted human login, without admin or target-scope checks.

    Authentication is established by delivery/library entrypoints, not by this
    carrier check. Every authenticated human may replace any connected Profile.
    """
    if context.actor.principal_type != "human":
        raise Forbidden("ProductProfile config replacement requires a human actor")
