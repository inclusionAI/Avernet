"""Service API Protocol for cron relay (proxy + listing)."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class CronRelayServiceProtocol(Protocol):
    """Service API for cron listing and request forwarding."""

    async def list_all_crons(self, *args: Any, **kwargs: Any) -> Any:
        """List ordinary runtimes and the authenticated user's existing Callers.

        Implicit Caller selection applies with no stage or online; explicit
        targeting and draft/verify filters retain their existing contracts.
        """
        ...

    async def list_crons_by_bot_page(
        self, user_id: str, nick_name: str, bot_page: int, bot_page_size: int,
        runtime_stage: str | None = None, authenticated_user_id: str | None = None,
    ) -> dict:
        """New explicit Bot page: complete static Bot total, runtime work after slice.

        Size is 1..20 and page >= 1. Empty/out-of-range pages include [] failures.
        Enumeration failure is a whole-request failure, never a partial total.
        """
        ...

    async def list_running_crons(self, *args: Any, **kwargs: Any) -> Any: ...

    async def get_cron_status(self, *args: Any, **kwargs: Any) -> Any: ...

    async def get_cron_detail(self, *args: Any, **kwargs: Any) -> Any: ...

    async def create_cron(self, *args: Any, **kwargs: Any) -> Any: ...

    async def update_cron(self, *args: Any, **kwargs: Any) -> Any: ...

    async def delete_cron(self, *args: Any, **kwargs: Any) -> Any: ...

    async def run_cron(self, *args: Any, **kwargs: Any) -> Any: ...

    async def get_cron_runs(self, *args: Any, **kwargs: Any) -> Any: ...

    async def find_auto_initiate_and_run(self, *args: Any, **kwargs: Any) -> Any: ...

    async def run_single_auto_initiate(self, *args: Any, **kwargs: Any) -> Any: ...

    async def forward_request(self, *args: Any, **kwargs: Any) -> Any: ...
