from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoModel,
)
from agentclaw.community.core.repository.implementations.task.todos.product_interaction_repository import (
    TodoProductInteractionRepository,
)
from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.errors import (
    TodoProductInteractionInFlightError,
    TodoProductInteractionNotCancellableError,
    TodoProductInteractionTransitionError,
)
from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    build_gate_failure_interaction_id,
    build_product_interaction_id,
    build_stop_request_id,
    build_todo_stop_request_id,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


def _todo_id(db, todo_id: str = "todo_1") -> str:
    with db.orm_session() as session:
        session.add(
            TodoModel(
                todo_id=todo_id,
                space_id=7,
                title="Product Todo",
                description="",
                template_id="team_1",
                template_version_id="rev_1",
                template_name_snapshot="Product Todo",
                participant_bindings_json="[]",
                bot_id="team_1",
                bot_name="Product team",
                status=TodoStatus.IN_PROGRESS.value,
                product_collet_id=22,
                created_by="human_1",
                env=get_current_env(),
                avernet_tenant=get_current_avernet_tenant(),
            )
        )
    return todo_id


@pytest.fixture
def repository(db):
    return TodoProductInteractionRepository(db)


def test_create_is_single_flight_and_rejects_wrong_reply_target(db, repository) -> None:
    todo_id = _todo_id(db)
    interaction_id = build_product_interaction_id()

    created = repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=interaction_id,
        client_request_id=interaction_id,
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请继续处理",
        product_collet_id=22,
    )
    assert created.delivery_state is TodoProductInteractionDeliveryState.SENDING

    with pytest.raises(TodoProductInteractionInFlightError) as exc_info:
        repository.create_interaction_single_flight(
            todo_id=todo_id,
            interaction_id=build_product_interaction_id(),
            client_request_id="client-request-2",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="第二条",
            product_collet_id=22,
        )
    assert exc_info.value.interaction_id == interaction_id


def test_cancel_uses_one_deterministic_stop_request_and_is_idempotent(
    db, repository
) -> None:
    todo_id = _todo_id(db, "todo_2")
    target_id = build_product_interaction_id()
    repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=target_id,
        client_request_id=target_id,
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请继续处理",
        product_collet_id=22,
    )

    stop = repository.request_cancel_and_create_stop(
        todo_id=todo_id,
        interaction_id=target_id,
        stop_interaction_id=build_stop_request_id(target_id),
        actor_id="human_1",
        actor_name=None,
        message=EXPLICIT_STOP_COMMAND,
        product_collet_id=22,
    )
    repeated = repository.request_cancel_and_create_stop(
        todo_id=todo_id,
        interaction_id=target_id,
        stop_interaction_id=build_stop_request_id(target_id),
        actor_id="human_1",
        actor_name=None,
        message=EXPLICIT_STOP_COMMAND,
        product_collet_id=22,
    )

    assert stop.interaction_id == build_stop_request_id(target_id)
    assert stop.target_interaction_id == target_id
    assert stop.kind is TodoProductInteractionKind.STOP_REQUEST
    assert repeated.interaction_id == stop.interaction_id
    assert (
        repository.get_interaction(
            todo_id=todo_id, interaction_id=target_id
        ).delivery_state
        is TodoProductInteractionDeliveryState.CANCEL_REQUESTED
    )
    blocking = repository.get_blocking_interaction(todo_id=todo_id)
    assert blocking is not None
    assert blocking.interaction_id == target_id
    with pytest.raises(TodoProductInteractionInFlightError) as exc_info:
        repository.create_interaction_single_flight(
            todo_id=todo_id,
            interaction_id=build_product_interaction_id(),
            client_request_id="client-request-stop",
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="human_1",
            actor_name=None,
            message="停止等待期间的新消息",
            product_collet_id=22,
        )
    assert exc_info.value.interaction_id == target_id


def test_todo_stop_request_is_durable_idempotent_and_due(db, repository) -> None:
    todo_id = _todo_id(db, "todo_stop")
    interaction_id = build_todo_stop_request_id(todo_id)

    created = repository.get_or_create_todo_stop_request(
        todo_id=todo_id,
        interaction_id=interaction_id,
        actor_id="owner_1",
        actor_name="Owner One",
        message=EXPLICIT_STOP_COMMAND,
        product_collet_id=22,
    )
    repeated = repository.get_or_create_todo_stop_request(
        todo_id=todo_id,
        interaction_id=interaction_id,
        actor_id="owner_1",
        actor_name="Owner One",
        message=EXPLICIT_STOP_COMMAND,
        product_collet_id=22,
    )

    assert created.interaction_id == interaction_id
    assert created.kind is TodoProductInteractionKind.STOP_REQUEST
    assert created.target_interaction_id is None
    assert created.delivery_state is TodoProductInteractionDeliveryState.SENDING
    assert repeated.interaction_id == interaction_id
    now = datetime.now(timezone.utc)
    due = repository.list_todo_stop_requests(now=now, limit=10)
    assert tuple(row.interaction_id for row in due) == (interaction_id,)


def test_todo_stop_request_is_not_expired_by_interaction_watchdog(db, repository) -> None:
    todo_id = _todo_id(db, "todo_stop_watchdog")
    interaction_id = build_todo_stop_request_id(todo_id)
    repository.get_or_create_todo_stop_request(
        todo_id=todo_id,
        interaction_id=interaction_id,
        actor_id="owner_1",
        actor_name="Owner One",
        message=EXPLICIT_STOP_COMMAND,
        product_collet_id=22,
    )
    now = datetime.now(timezone.utc) + timedelta(minutes=10)

    stale = repository.list_stale_interactions(
        now=now, unclaimed_before=now, limit=10
    )

    assert tuple(row.interaction_id for row in stale) == ()


def test_state_transitions_fail_closed_after_terminal_state(db, repository) -> None:
    todo_id = _todo_id(db, "todo_3")
    interaction_id = build_product_interaction_id()
    repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=interaction_id,
        client_request_id=interaction_id,
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请求",
        product_collet_id=22,
    )
    completed = repository.complete_interaction(
        interaction_id=interaction_id,
        response_type="RE_DO",
        response_message="已重做",
    )
    assert completed.delivery_state is TodoProductInteractionDeliveryState.SUCCEEDED

    with pytest.raises(TodoProductInteractionTransitionError):
        repository.complete_interaction(
            interaction_id=interaction_id,
            response_type="RE_DO",
            response_message="重复回写",
        )
    with pytest.raises(TodoProductInteractionNotCancellableError):
        repository.request_cancel_and_create_stop(
            todo_id=todo_id,
            interaction_id=interaction_id,
            stop_interaction_id=build_stop_request_id(interaction_id),
            actor_id="human_1",
            actor_name=None,
            message="停止",
            product_collet_id=22,
        )


def test_system_gate_failure_is_idempotent_and_does_not_block_human(
    db, repository
) -> None:
    todo_id = _todo_id(db, "todo_system")
    interaction_id = build_gate_failure_interaction_id(todo_id, 101)

    created = repository.get_or_create_system_interaction(
        todo_id=todo_id,
        interaction_id=interaction_id,
        kind=TodoProductInteractionKind.GATE_FAILURE,
        actor_id="todo_assistant",
        actor_name="待办助手",
        message="门禁未通过",
        product_collet_id=22,
    )
    repeated = repository.get_or_create_system_interaction(
        todo_id=todo_id,
        interaction_id=interaction_id,
        kind=TodoProductInteractionKind.GATE_FAILURE,
        actor_id="todo_assistant",
        actor_name="待办助手",
        message="重复扫描不应覆盖",
        product_collet_id=22,
    )
    human = repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=build_product_interaction_id(),
        client_request_id="client-system-human",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="人工补充",
        product_collet_id=22,
    )

    assert repeated.interaction_id == created.interaction_id
    assert repeated.request_message == "门禁未通过"
    assert repository.get_blocking_interaction(todo_id=todo_id).interaction_id == (
        human.interaction_id
    )
    assert repository.list_gate_failure_interactions(limit=10) == (created,)
    claimed_gated = repository.claim_interaction_execution(
        interaction_id=created.interaction_id,
        now=datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc),
        delivery_deadline_at=datetime(2027, 1, 2, 12, 10, tzinfo=timezone.utc),
    )
    assert claimed_gated is not None
    assert repository.list_gate_failure_interactions(limit=10) == ()
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    repository.claim_interaction_execution(
        interaction_id=human.interaction_id,
        now=now - timedelta(minutes=7),
        delivery_deadline_at=now - timedelta(minutes=1),
    )
    stale = repository.list_stale_interactions(
        now=now,
        unclaimed_before=now - timedelta(minutes=6),
        limit=10,
    )
    assert [row.interaction_id for row in stale] == [human.interaction_id]


def test_failed_gate_interaction_keeps_planner_response(db, repository) -> None:
    todo_id = _todo_id(db, "todo_gate_no_replan")
    interaction_id = build_gate_failure_interaction_id(todo_id, 103)
    repository.get_or_create_system_interaction(
        todo_id=todo_id,
        interaction_id=interaction_id,
        kind=TodoProductInteractionKind.GATE_FAILURE,
        actor_id="todo_assistant",
        actor_name="待办助手",
        message="门禁未通过",
        product_collet_id=22,
    )

    failed = repository.fail_interaction(
        interaction_id=interaction_id,
        failure_code="gate_failure_not_replanned",
        response_type="DO_NOTHING",
        response_message="保持当前方案",
    )

    assert failed.delivery_state is TodoProductInteractionDeliveryState.FAILED
    assert failed.failure_code == "gate_failure_not_replanned"
    assert failed.response is not None
    assert failed.response.type == "DO_NOTHING"
    assert failed.response.message == "保持当前方案"


def test_system_interaction_does_not_change_latest_human_reply_target(
    db, repository
) -> None:
    todo_id = _todo_id(db, "todo_reply")
    first_id = build_product_interaction_id()
    repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=first_id,
        client_request_id="client-first",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="第一轮",
        product_collet_id=22,
    )
    repository.complete_interaction(
        interaction_id=first_id,
        response_type="OPTIMIZE",
        response_message="已调整",
    )
    repository.get_or_create_system_interaction(
        todo_id=todo_id,
        interaction_id=build_gate_failure_interaction_id(todo_id, 102),
        kind=TodoProductInteractionKind.GATE_FAILURE,
        actor_id="todo_assistant",
        actor_name="待办助手",
        message="门禁未通过",
        product_collet_id=22,
    )

    reply = repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=build_product_interaction_id(),
        client_request_id="client-reply",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="继续补充",
        product_collet_id=22,
        reply_to_interaction_id=first_id,
    )

    assert reply.target_interaction_id == first_id


def test_system_interaction_rejects_non_gate_failure_kind(db, repository) -> None:
    todo_id = _todo_id(db, "todo_invalid_system")

    with pytest.raises(ValidationError, match="unsupported system interaction kind"):
        repository.get_or_create_system_interaction(
            todo_id=todo_id,
            interaction_id=build_product_interaction_id(),
            kind=TodoProductInteractionKind.HUMAN_MESSAGE,
            actor_id="todo_assistant",
            actor_name="待办助手",
            message="非法系统互动",
            product_collet_id=22,
        )


def test_client_request_id_replays_one_interaction(db, repository) -> None:
    todo_id = _todo_id(db, "todo_4")
    interaction_id = build_product_interaction_id()

    first = repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=interaction_id,
        client_request_id="client-request-4",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请继续处理",
        product_collet_id=22,
    )
    replay = repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=build_product_interaction_id(),
        client_request_id="client-request-4",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请继续处理",
        product_collet_id=22,
    )

    assert replay == first
    assert (
        repository.get_interaction(
            todo_id=todo_id, interaction_id=replay.interaction_id
        ).client_request_id
        == "client-request-4"
    )


def test_execution_claim_is_one_shot_and_watchdog_uses_deadline(db, repository) -> None:
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    todo_id = _todo_id(db, "todo_5")
    interaction_id = build_product_interaction_id()
    created = repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=interaction_id,
        client_request_id="client-request-5",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请继续处理",
        product_collet_id=22,
    )
    assert created.attempt_count == 0

    claimed = repository.claim_interaction_execution(
        interaction_id=interaction_id,
        now=now,
        delivery_deadline_at=now + timedelta(minutes=6),
    )
    assert claimed is not None
    assert claimed.attempt_count == 1
    assert claimed.delivery_deadline_at is not None
    assert claimed.last_attempt_at is not None
    assert (
        repository.claim_interaction_execution(
            interaction_id=interaction_id,
            now=now,
            delivery_deadline_at=now + timedelta(minutes=6),
        )
        is None
    )

    assert (
        repository.list_stale_interactions(
            now=now + timedelta(minutes=5),
            unclaimed_before=now - timedelta(minutes=1),
            limit=10,
        )
        == ()
    )
    stale = repository.list_stale_interactions(
        now=now + timedelta(minutes=6),
        unclaimed_before=now,
        limit=10,
    )
    assert [row.interaction_id for row in stale] == [interaction_id]


def test_watchdog_includes_cancel_requested_target(db, repository) -> None:
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    todo_id = _todo_id(db, "todo_6")
    interaction_id = build_product_interaction_id()
    repository.create_interaction_single_flight(
        todo_id=todo_id,
        interaction_id=interaction_id,
        client_request_id="client-request-6",
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id="human_1",
        actor_name=None,
        message="请继续处理",
        product_collet_id=22,
    )
    repository.claim_interaction_execution(
        interaction_id=interaction_id,
        now=now,
        delivery_deadline_at=now + timedelta(minutes=6),
    )
    stop_id = build_stop_request_id(interaction_id)
    repository.request_cancel_and_create_stop(
        todo_id=todo_id,
        interaction_id=interaction_id,
        stop_interaction_id=stop_id,
        actor_id="human_1",
        actor_name=None,
        message=EXPLICIT_STOP_COMMAND,
        product_collet_id=22,
    )
    repository.claim_interaction_execution(
        interaction_id=stop_id,
        now=now,
        delivery_deadline_at=now + timedelta(minutes=12),
    )

    stale = repository.list_stale_interactions(
        now=now + timedelta(minutes=6),
        unclaimed_before=now,
        limit=10,
    )

    assert [row.interaction_id for row in stale] == [interaction_id]
    assert stale[0].delivery_state is (
        TodoProductInteractionDeliveryState.CANCEL_REQUESTED
    )
