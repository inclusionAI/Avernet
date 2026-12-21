"""BOT viewer resolution shared by internal Todo read adapters."""

from __future__ import annotations

from fastapi import HTTPException

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.bot_scope import require_todo_bot_owner_id
from agentclaw.community.core.task.todos.errors import (
    TodoBotAmbiguousError,
    TodoBotScopeError,
)
from agentclaw.community.core.task.todos.models import MAX_BOT_ID_LENGTH


def normalize_bot_viewer(
    *, viewer_author_type: str | None, viewer_author_id: str | None
) -> str:
    """Validate and normalize the public BOT viewer query pair."""
    if viewer_author_type is None or viewer_author_id is None:
        raise HTTPException(
            status_code=422,
            detail="viewer_author_type and viewer_author_id must be provided together",
        )
    if viewer_author_type.strip().upper() != "BOT":
        raise HTTPException(status_code=422, detail="viewer_author_type must be BOT")
    normalized_bot_id = viewer_author_id.strip()
    if not normalized_bot_id:
        raise HTTPException(
            status_code=422, detail="viewer_author_id must not be empty"
        )
    if len(normalized_bot_id) > MAX_BOT_ID_LENGTH:
        raise HTTPException(status_code=422, detail="viewer_author_id is too long")
    return normalized_bot_id


def resolve_bot_viewer_actor(
    *,
    viewer_author_id: str,
    space_id: int,
    bot_repository: BotRepository,
    space_access: SpaceAccessServiceProtocol,
) -> str:
    """Resolve the Bot's owner after checking membership in the target Space.

    The Bot's own stored Space is intentionally not used as the access check:
    a Bot may be deployed elsewhere while its owner remains a member of the
    Space whose Todo is being read.
    """
    space_access.require_space(space_id=space_id)
    candidates = bot_repository.list_live_by_bot_id(viewer_author_id)
    if not candidates:
        raise TodoBotScopeError("Bot is not available in this Space")
    if len(candidates) > 1:
        raise TodoBotAmbiguousError("Bot id is ambiguous")
    owner_id = require_todo_bot_owner_id(candidates[0])
    space_access.require_space_member(space_id=space_id, user_id=owner_id)
    return owner_id


__all__ = ["normalize_bot_viewer", "resolve_bot_viewer_actor"]
