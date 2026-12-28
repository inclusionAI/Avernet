"""Value objects for the user-level Bot pin preference contract."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class BotPinRecord:
    """One persisted pin row.

    ``scope`` is the list the pin belongs to. Conversation groups use
    ``conversation:managed`` / ``conversation:team`` / ``conversation:friend``;
    the Bot management page uses ``space:<space_id>`` so every space keeps its
    own independent set.
    """

    id: int
    user_id: str
    scope: str
    bot_id: str
    sort_order: int
    env: str | None
    gmt_created: datetime | None = None
    gmt_modified: datetime | None = None
