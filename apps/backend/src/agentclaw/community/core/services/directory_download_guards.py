"""Wall-clock and disconnect guards for the directory-download walk.

``ResourceFileService.iter_directory_files`` walks a device with one listing
and one read per entry and no inherent bound on wall time. On a large
workspace that run takes minutes — past the ~60 s cut of the gateway in
front of the route — and once the gateway severs the client the walk used to
keep running server-side (orphaned walks observed spanning 18 minutes
online), piling concurrent retries onto one device until its reads degrade
to 5xx. The ``guard`` returned here is awaited before every device
round-trip of a walk, turning both failure modes into classified, quiet
verdicts: a budget overrun raises ``DirectoryDownloadTimeoutError`` and a
departed client raises ``ClientDisconnectedError``.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from agentclaw.community.core.resources.service import (
    ClientDisconnectedError,
    DirectoryDownloadTimeoutError,
)
from agentclaw.community.log import get_logger

logger = get_logger()

#: Whole-walk budget, deliberately south of the ~60 s the gateway in front
#: of the download route waits before cutting the connection, so the route
#: answers a classified 503 of its own instead of a raw cut with the walk
#: still running behind it.
DIRECTORY_DOWNLOAD_TIME_BUDGET_SECONDS: float = 45.0


def make_walk_guards(
    *,
    time_budget: float | None = DIRECTORY_DOWNLOAD_TIME_BUDGET_SECONDS,
    should_abort: Callable[[], Awaitable[bool]] | None = None,
) -> Callable[[str], Awaitable[None]]:
    """Build the ``guard(rel)`` a walk awaits before each device round-trip.

    ``time_budget`` counts from this call (walk start). The budget is soft —
    one in-flight device call can overrun it — so a bounded walk is budget
    plus one call, not budget sharp. ``should_abort`` failures are swallowed
    on purpose: in a real deployment the probe is a cheap, non-raising
    receive poll, and a broken probe must not kill a live download.
    """
    started = time.monotonic()

    async def guard(rel: str) -> None:
        if time_budget is not None and time.monotonic() - started >= time_budget:
            logger.warning(
                "[directory_download] exceeded the %.0fs time budget at %s",
                time_budget,
                rel,
            )
            raise DirectoryDownloadTimeoutError(
                f"directory download exceeded the "
                f"{time_budget:.0f}s time budget at {rel!r}"
            )
        if should_abort is not None:
            try:
                disconnected = await should_abort()
            except Exception:  # noqa: BLE001 — fail-open, see the docstring
                return
            if disconnected:
                logger.info(
                    "[directory_download] client disconnected; aborting walk at %s",
                    rel,
                )
                raise ClientDisconnectedError(
                    "client disconnected during the directory download"
                )

    return guard
