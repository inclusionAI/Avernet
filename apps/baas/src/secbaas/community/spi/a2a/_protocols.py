from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from fastapi import APIRouter

from secbaas.community.api.a2a import (
    A2aGatewayChunk,
    A2aGatewayRequest,
    A2aRunReceipt,
    A2aTarget,
    A2aTaskResult,
)


@runtime_checkable
class A2aRemoteClient(Protocol):
    """Outbound A2A client returned by a gateway transport plugin."""

    def stream(self, request: A2aGatewayRequest) -> AsyncIterator[A2aGatewayChunk]:
        """Invoke the remote agent and yield its incremental projection."""

    async def close(self) -> None:
        """Release transport resources owned by this client."""


@runtime_checkable
class A2aRunDispatcher(Protocol):
    """BaaS callback that accepts a decoded A2A task into the run queue."""

    async def dispatch(self, request: A2aGatewayRequest) -> A2aRunReceipt:
        """Enqueue a new task, not a continuation, with one task/run ID."""


@runtime_checkable
class A2aTaskManager(Protocol):
    """BaaS callback that controls a persisted A2A task."""

    def cancel(self, task_id: str) -> bool:
        """Cancel a non-terminal task; return whether state changed."""

    async def wait_result(
        self,
        task_id: str,
        *,
        timeout_seconds: float = 660.0,
    ) -> A2aTaskResult:
        """Wait until the BaaS run reaches a terminal state.

        The bounded wait defaults to the BaaS single-task timeout.  A caller
        may choose a shorter deadline, but must not be able to request an
        unbounded HTTP handler wait.
        """


@runtime_checkable
class A2aGatewayPlugin(Protocol):
    """Transport plugin for the generic BaaS A2A gateway.

    Implementations own both sides of the A2A envelope:

    * ``build_router`` exposes protocol-specific HTTP routes and delegates the
      decoded task to the BaaS run dispatcher.
    * ``create_remote_client`` creates the outbound client used after BaaS
      resolves a target bot.

    The open-source package only ships a no-op implementation.  The internal
    SDK-backed implementation is registered by an enterprise overlay through
    the plugin registry.
    """

    def build_router(
        self,
        *,
        run_dispatcher: A2aRunDispatcher,
        task_engine: A2aTaskManager,
        public_base_url: str,
    ) -> APIRouter:
        """Build HTTP routes owned by the selected A2A transport."""

    def create_remote_client(self, target: A2aTarget) -> A2aRemoteClient:
        """Create an outbound client for a resolved target bot."""
