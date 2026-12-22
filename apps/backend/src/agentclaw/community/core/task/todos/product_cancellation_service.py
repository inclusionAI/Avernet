"""Asynchronously stop Product runtimes after a Todo is cancelled locally."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todo_product_interactions import (
    TodoProductInteractionRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.product_cancellation_protocol import (
    TodoProductCancellationServiceProtocol,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_ACTOR_NAME_LENGTH,
    MAX_TODO_ID_LENGTH,
    TodoStatus,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    build_todo_stop_request_id,
)
from agentclaw.community.log import get_logger

# The recorded stop-request message mirrors the command the product runtime
# actually delivers, so records and delivered feedback stay consistent with
# the explicit-stop consent grammar (see feedback_shutdown).
_STOP_MESSAGE = EXPLICIT_STOP_COMMAND
_SHUTDOWN_TIMEOUT_SECONDS = 5 * 60


class TodoProductCancellationService(TodoProductCancellationServiceProtocol):
    """Own the durable whole-Todo stop queue, not the visible Todo state."""

    @inject
    def __init__(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        interactions: TodoProductInteractionRepositoryProtocol,
    ) -> None:
        self._todos = todos
        self._product_profiles = product_profiles
        self._interactions = interactions
        self._logger = get_logger()

    async def submit_stop_request(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str,
        product_collet_id: int,
    ) -> TodoProductInteraction:
        normalized_todo = self._required(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor = self._required(actor_id, "actor_id", MAX_ACTOR_ID_LENGTH)
        normalized_actor_name = self._required(
            actor_name, "actor_name", MAX_ACTOR_NAME_LENGTH
        )
        self._require_collet(product_collet_id)
        return await asyncio.to_thread(
            self._interactions.get_or_create_todo_stop_request,
            todo_id=normalized_todo,
            interaction_id=build_todo_stop_request_id(normalized_todo),
            actor_id=normalized_actor,
            actor_name=normalized_actor_name,
            message=_STOP_MESSAGE,
            product_collet_id=product_collet_id,
        )

    async def process_due_stop_requests(
        self,
        *,
        now: datetime,
        batch_size: int,
        retry_after: timedelta,
    ) -> dict[str, int]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if type(batch_size) is not int or batch_size <= 0:
            raise ValidationError("batch_size must be positive")
        if retry_after.total_seconds() <= 0:
            raise ValidationError("retry_after must be positive")
        backlog = await asyncio.to_thread(
            self._interactions.list_todo_stop_requests,
            now=now,
            limit=batch_size,
        )
        if not backlog:
            return {"inspected": 0, "claimed": 0, "stopped": 0, "retried": 0}
        outcomes = await asyncio.gather(
            *(
                self._process_stop(interaction, now=now, retry_after=retry_after)
                for interaction in backlog
            )
        )
        return {
            "inspected": len(outcomes),
            "claimed": sum(outcome[1] for outcome in outcomes),
            "stopped": sum(outcome[0] == "stopped" for outcome in outcomes),
            "retried": sum(outcome[0] == "retried" for outcome in outcomes),
        }

    async def _process_stop(
        self,
        interaction: TodoProductInteraction,
        *,
        now: datetime,
        retry_after: timedelta,
    ) -> tuple[str, bool]:
        deadline = now + timedelta(seconds=_SHUTDOWN_TIMEOUT_SECONDS)
        claimed = await asyncio.to_thread(
            self._interactions.begin_delivery_attempt,
            interaction_id=interaction.interaction_id,
            now=now,
            delivery_deadline_at=deadline,
            lease_until=now + retry_after,
        )
        if claimed is None:
            return "already_claimed", False
        try:
            todo = await asyncio.to_thread(
                self._todos.get_todo,
                todo_id=interaction.todo_id,
            )
            if todo.status is not TodoStatus.CANCELLED:
                await self._retry(claimed, "todo_not_cancelled", now, retry_after)
                return "retried", True
            if todo.product_collet_id != interaction.product_collet_id:
                await self._retry(claimed, "todo_runtime_rebound", now, retry_after)
                return "retried", True

            context = ActorContext(
                actor=PrincipalRef("human", claimed.actor_id),
                source="todo_product_cancellation",
            )
            with actor_context_scope(context):
                result = await asyncio.wait_for(
                    self._product_profiles.request_shutdown(
                        interaction.product_collet_id,
                        claimed.interaction_id,
                    ),
                    timeout=_SHUTDOWN_TIMEOUT_SECONDS,
                )
            if not result.stopped:
                await self._retry(
                    claimed, "product_shutdown_rejected", now, retry_after
                )
                return "retried", True
            await asyncio.to_thread(
                self._interactions.mark_cancelled,
                todo_id=interaction.todo_id,
                interaction_id=claimed.interaction_id,
            )
            return "stopped", True
        except Exception as exc:  # noqa: BLE001 - a stop must remain retryable
            self._logger.error(
                "[todo][product-cancellation] stop failed "
                "todo_id=%s interaction_id=%s error=%s",
                interaction.todo_id,
                interaction.interaction_id,
                exc,
            )
            await self._retry(claimed, "product_shutdown_unavailable", now, retry_after)
            return "retried", True

    async def _retry(
        self,
        interaction: TodoProductInteraction,
        failure_code: str,
        now: datetime,
        retry_after: timedelta,
    ) -> None:
        try:
            await asyncio.to_thread(
                self._interactions.schedule_retry,
                interaction_id=interaction.interaction_id,
                failure_code=failure_code,
                next_retry_at=now + retry_after,
            )
        except Exception as exc:  # noqa: BLE001 - keep the scheduler alive
            self._logger.error(
                "[todo][product-cancellation] retry write failed "
                "interaction_id=%s error=%s",
                interaction.interaction_id,
                exc,
            )

    @staticmethod
    def _require_collet(product_collet_id: int) -> None:
        if type(product_collet_id) is not int or product_collet_id <= 0:
            raise ValidationError("product_collet_id must be a positive integer")

    @staticmethod
    def _required(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            raise ValidationError(f"{field} must not be empty")
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized


__all__ = ["TodoProductCancellationService"]
