"""Who may hand a Bot over: service Bots anywhere, others only in Team Spaces."""

from agentclaw.community.core.bot_management.owner_handoff.contracts import (
    HandoffError,
)
from agentclaw.community.core.spaces.models import SpaceType


def assert_handoff_scope(
    *, bot_id: str, bot_type: str | None, space_type: SpaceType | None
) -> None:
    """Reject the default Bot and non-service Bots outside a Team Space.

    Responsibility handoff is credential-backed for every Bot type. The legacy
    ``service``-only admission rule predates Team Spaces and is narrowed here:
    a non-service (personal) Bot may hand off only while it remains assigned to
    a Team Space. Personal-Space non-service Bots stay closed because their
    credential and device lifecycle follows the personal owner.
    """
    if bot_id == "default":
        raise HandoffError("SERVICE_BOT_REQUIRED")
    if bot_type == "service":
        return
    if space_type == SpaceType.TEAM:
        return
    raise HandoffError("SERVICE_BOT_REQUIRED")
