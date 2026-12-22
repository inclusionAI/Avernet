"""Protocol for product-side Bot-team review notification dispatch."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable


@runtime_checkable
class TodoBotTeamReviewNotifyServiceProtocol(Protocol):
    """Scan Product review waits and deliver configured Bot messages."""

    async def execute_once(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> dict[str, int | list[str]]: ...


__all__ = ["TodoBotTeamReviewNotifyServiceProtocol"]
