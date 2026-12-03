"""G1 authority for the exceptional, cross-scope Profile config write."""

from agentclaw.community.core.access import admin_scopes
from agentclaw.community.core.errors import Forbidden

from .actor_context import ActorContext


def require_profile_config_admin(context: ActorContext) -> None:
    """Only configured human super-admins may write outside tenant/env scope."""
    if (
        context.actor.principal_type != "human"
        or context.actor.principal_id not in admin_scopes.super_admin()
    ):
        raise Forbidden("ProductProfile config replacement requires a super-admin")
