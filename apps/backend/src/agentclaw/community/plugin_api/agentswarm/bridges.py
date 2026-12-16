"""Per-run execution resources the worker opens around a slice.

A slice runs concurrently with its neighbours on the same pod, so the thread
pools a bot agent talks through have to belong to the run rather than to the
pod. One shared pair let a run's chat legs — each able to hold a thread for
``bot_chat_timeout_seconds`` — occupy every thread and starve another run's
bot creation, which is the stall that made a burst of spawns time out.

The worker decides the lifecycle (open when a slice starts, close when it
ends); the transport owns what a run's pools actually are (which engines, how
a chat round trip is bridged, what a thread is named). That split is why this
seam exists: the worker is core and must not import the transport's concrete
module, so it asks the composition root for something that satisfies this
protocol and the plugin behind it does the work.

Sizes come from the run: ``max_width`` is the run's own concurrency, and both
pools are sized from it, so one run can never ask for more capacity than its
slice is allowed to use.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class RunBridgeProtocol(Protocol):
    """The seam a transport exposes so the worker can scope pools per run."""

    def open(self, run_id: str, max_workers: int) -> None:
        """Create (or reuse) ``run_id``'s execution resources.

        Idempotent: re-opening an already open run returns its existing
        resources rather than replacing them, because a resumed slice must
        find the pools its earlier attempt was using.
        """
        ...

    def close(self, run_id: str) -> None:
        """Release ``run_id``'s resources.

        Idempotent and safe for a run that never opened: teardown paths
        (drain, lease lost, a slice that failed before its first agent) all
        funnel here and must not fail on an absent registration.
        """
        ...


__all__ = ["RunBridgeProtocol"]
