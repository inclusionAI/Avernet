"""Durable Collet-scoped planner conversations, independent of worker sessions."""

import asyncio
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

from ..errors import ContextCollabValidationError as Invalid
from ..g1_secure_govern.actor_context import ActorContext
from ..l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
    OpenApiBotError,
)
from .rollout_contracts import ExecutionIdentity
from .runtime_logging import runtime_logged


@dataclass(frozen=True)
class ReplanningConversation:
    collet_id: int
    identity: ExecutionIdentity
    first_message_id: str
    first_request_digest: str
    session_id: str | None = None


class ReplanningConversationRepository(Protocol):
    """Reserve once per trusted scope/Collet, then bind a real provider session.

    Before binding, only an identical bootstrap request may retry its reserved
    provider message ID. A different request or changed planner identity conflicts.
    Binding is idempotent and immutable; it never changes the rollout revision,
    accepts feedback, dispatches work or grants runtime authority.
    """

    def reserve(
        self,
        collet_id: int,
        identity: ExecutionIdentity,
        request_digest: str,
        context: ActorContext,
    ) -> ReplanningConversation: ...

    def bind(self, conversation: ReplanningConversation, session_id: str) -> None: ...


@runtime_logged
async def wait_for_replanning_run(
    bot: OpenApiBotDeliveryPort,
    run_id: str,
    *,
    timeout: float = 300,
    poll_interval: float = 5,
) -> dict:
    """Poll an already-bound message without sending another planning request."""
    deadline = monotonic() + timeout
    while True:
        run = await bot.get_run(run_id)
        if type(run) is not dict:
            raise Invalid("replanning Bot returned an invalid run result")
        if type(run.get("status")) is not str or not run["status"].strip():
            raise Invalid("replanning Bot run returned no status")
        if run["status"].upper() in {"COMPLETED", "FAILED"}:
            return run
        if monotonic() >= deadline:
            raise OpenApiBotError(
                "replanning Bot run did not finish within its timeout"
            )
        await asyncio.sleep(poll_interval)
