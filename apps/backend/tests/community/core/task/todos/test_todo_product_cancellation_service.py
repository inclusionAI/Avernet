from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.todos.product_cancellation_service import (
    TodoProductCancellationService,
)

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
RETRY_AFTER = timedelta(seconds=2)


@dataclass
class _Interactions:
    row: TodoProductInteraction
    cancelled: list[str]
    retry_calls: list[dict[str, Any]]

    def __post_init__(self) -> None:
        self.cancelled = []
        self.retry_calls = []

    def list_todo_stop_requests(
        self, *, now: datetime, limit: int
    ) -> tuple[TodoProductInteraction, ...]:
        del now, limit
        return (self.row,)

    def begin_delivery_attempt(
        self,
        *,
        interaction_id: str,
        now: datetime,
        delivery_deadline_at: datetime,
        lease_until: datetime,
    ) -> TodoProductInteraction:
        assert interaction_id == self.row.interaction_id
        return replace(
            self.row,
            attempt_count=self.row.attempt_count + 1,
            last_attempt_at=now,
            delivery_deadline_at=delivery_deadline_at,
            next_retry_at=lease_until,
        )

    def schedule_retry(
        self,
        *,
        interaction_id: str,
        failure_code: str,
        next_retry_at: datetime,
    ) -> TodoProductInteraction:
        self.retry_calls.append(
            {
                "interaction_id": interaction_id,
                "failure_code": failure_code,
                "next_retry_at": next_retry_at,
            }
        )
        self.row = replace(
            self.row,
            delivery_state=TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
            failure_code=failure_code,
            next_retry_at=next_retry_at.isoformat(),
        )
        return self.row

    def mark_cancelled(self, *, todo_id: str, interaction_id: str) -> None:
        assert todo_id == self.row.todo_id
        self.cancelled.append(interaction_id)


@dataclass
class _Todos:
    todo: TodoRecord

    def get_todo(self, *, todo_id: str) -> TodoRecord:
        assert todo_id == self.todo.todo_id
        return self.todo


@dataclass
class _Products:
    result: object
    calls: list[dict[str, Any]]

    def __post_init__(self) -> None:
        self.calls = []

    async def request_shutdown(self, collet_id: int, shutdown_uuid: str) -> object:
        self.calls.append({"collet_id": collet_id, "shutdown_uuid": shutdown_uuid})
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _stop_row() -> TodoProductInteraction:
    return TodoProductInteraction(
        interaction_id="todo_cancel:todo_1:v1",
        client_request_id="todo_cancel:todo_1:v1",
        todo_id="todo_1",
        kind=TodoProductInteractionKind.STOP_REQUEST,
        actor_id="owner_1",
        actor_name="Owner One",
        request_message=EXPLICIT_STOP_COMMAND,
        delivery_state=TodoProductInteractionDeliveryState.SENDING,
        product_collet_id=22,
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
    )


def _todo(status: TodoStatus) -> TodoRecord:
    values: dict[str, Any] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Product Todo",
        "description": "",
        "bot_id": "team_1",
        "bot_name": "Product team",
        "status": status,
        "collab_context_id": None,
        "created_by": "owner_1",
        "created_at": NOW,
        "updated_at": NOW,
        "template_id": "team_1",
        "template_version_id": "rev_1",
        "current_stage_instance_id": "stage_1",
        "product_collet_id": 22,
    }
    return TodoRecord(**values)


def test_due_stop_request_calls_product_shutdown_and_cancels_queue() -> None:
    interactions = _Interactions(_stop_row(), cancelled=[], retry_calls=[])
    products = _Products(result=type("Shutdown", (), {"stopped": True})(), calls=[])
    service = TodoProductCancellationService(
        todos=_Todos(_todo(TodoStatus.CANCELLED)),
        product_profiles=products,  # type: ignore[arg-type]
        interactions=interactions,
    )

    result = asyncio.run(
        service.process_due_stop_requests(
            now=NOW, batch_size=10, retry_after=RETRY_AFTER
        )
    )

    assert result == {"inspected": 1, "claimed": 1, "stopped": 1, "retried": 0}
    assert products.calls == [
        {"collet_id": 22, "shutdown_uuid": "todo_cancel:todo_1:v1"}
    ]
    assert interactions.cancelled == ["todo_cancel:todo_1:v1"]
    assert interactions.retry_calls == []


def test_stop_request_waits_until_todo_is_locally_cancelled() -> None:
    interactions = _Interactions(_stop_row(), cancelled=[], retry_calls=[])
    products = _Products(result=type("Shutdown", (), {"stopped": True})(), calls=[])
    service = TodoProductCancellationService(
        todos=_Todos(_todo(TodoStatus.IN_PROGRESS)),
        product_profiles=products,  # type: ignore[arg-type]
        interactions=interactions,
    )

    result = asyncio.run(
        service.process_due_stop_requests(
            now=NOW, batch_size=10, retry_after=RETRY_AFTER
        )
    )

    assert result == {"inspected": 1, "claimed": 1, "stopped": 0, "retried": 1}
    assert products.calls == []
    assert interactions.cancelled == []
    assert interactions.retry_calls[0]["failure_code"] == "todo_not_cancelled"


def test_product_shutdown_failure_is_kept_retryable() -> None:
    interactions = _Interactions(_stop_row(), cancelled=[], retry_calls=[])
    products = _Products(result=TimeoutError("runtime unavailable"), calls=[])
    service = TodoProductCancellationService(
        todos=_Todos(_todo(TodoStatus.CANCELLED)),
        product_profiles=products,  # type: ignore[arg-type]
        interactions=interactions,
    )

    result = asyncio.run(
        service.process_due_stop_requests(
            now=NOW, batch_size=10, retry_after=RETRY_AFTER
        )
    )

    assert result == {"inspected": 1, "claimed": 1, "stopped": 0, "retried": 1}
    assert interactions.cancelled == []
    assert interactions.retry_calls[0]["failure_code"] == "product_shutdown_unavailable"


def test_process_rejects_naive_time() -> None:
    interactions = _Interactions(_stop_row(), cancelled=[], retry_calls=[])
    products = _Products(result=type("Shutdown", (), {"stopped": True})(), calls=[])
    service = TodoProductCancellationService(
        todos=_Todos(_todo(TodoStatus.CANCELLED)),
        product_profiles=products,  # type: ignore[arg-type]
        interactions=interactions,
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        asyncio.run(
            service.process_due_stop_requests(
                now=datetime(2026, 12, 12),
                batch_size=10,
                retry_after=RETRY_AFTER,
            )
        )


@pytest.mark.parametrize(
    ("batch_size", "retry_after"),
    [(0, RETRY_AFTER), (10, timedelta())],
)
def test_process_rejects_invalid_limits(
    batch_size: int, retry_after: timedelta
) -> None:
    interactions = _Interactions(_stop_row(), cancelled=[], retry_calls=[])
    products = _Products(result=type("Shutdown", (), {"stopped": True})(), calls=[])
    service = TodoProductCancellationService(
        todos=_Todos(_todo(TodoStatus.CANCELLED)),
        product_profiles=products,  # type: ignore[arg-type]
        interactions=interactions,
    )

    with pytest.raises(ValidationError):
        asyncio.run(
            service.process_due_stop_requests(
                now=NOW,
                batch_size=batch_size,
                retry_after=retry_after,
            )
        )


def test_stop_request_message_satisfies_explicit_stop_consent() -> None:
    """The recorded stop-request message must carry the consent grammar.

    ``_deliver`` in the interaction service forwards this text verbatim as
    interactive feedback, so a message that misses the grammar turns every
    replan SHUTDOWN decision into a rejected, retried cancellation
    (CDO 2026-12-16).
    """
    from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
        is_explicit_shutdown_request,
    )
    from agentclaw.community.core.task.todos.product_cancellation_service import (
        _STOP_MESSAGE as queued_message,
    )
    from agentclaw.community.core.task.todos.services.todo_product_interaction_service import (
        _STOP_MESSAGE as delivered_message,
    )

    assert is_explicit_shutdown_request(queued_message)
    assert is_explicit_shutdown_request(delivered_message)
    assert queued_message == delivered_message
