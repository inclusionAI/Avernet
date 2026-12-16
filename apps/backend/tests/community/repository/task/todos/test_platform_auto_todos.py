"""Mode survives the actual Todo SQL storage and domain authorization path."""

from unittest.mock import Mock


from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
    TodoRepository,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.todos.collaboration.protocol import (
    TodoCollaborationPort,
)
from agentclaw.community.core.task.todos.execution_protocol import (
    TodoExecutionServiceProtocol,
)
from agentclaw.community.core.task.todos.models import TodoMode, TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import TodoOwnerInput
from agentclaw.community.core.task.todos.services.todo_service import TodoService


def test_platform_auto_preserves_mode_and_space_access_without_bot_resolution(db):
    repository = TodoRepository(db)
    access, bots = Mock(spec=SpaceAccessServiceProtocol), Mock(spec=BotRepository)
    access.require_space_member.return_value = (Mock(), Mock())
    service = TodoService(
        repository,
        access,
        bots,
        Mock(spec=TodoCollaborationPort),
        Mock(spec=TodoExecutionServiceProtocol),
    )
    todo = service.create_todo(
        space_id=7,
        actor_id="creator",
        title="delegate",
        description="objective",
        bot_id=None,
        owner=TodoOwnerInput("human", "Owner"),
        mode=TodoMode.PLATFORM_AUTO,
    )
    assert todo.mode is TodoMode.PLATFORM_AUTO
    assert todo.bot_id == ""
    assert todo.owner_id == "human"
    assert repository.get_todo(todo_id=todo.todo_id).mode is TodoMode.PLATFORM_AUTO
    access.require_space_member.assert_called_once_with(
        space_id=7, user_id="creator", env=None
    )
    assert not bots.mock_calls


def test_sql_manual_default_is_preserved(db):
    repository = TodoRepository(db)
    todo = repository.create_todo(
        space_id=7,
        title="manual",
        description="",
        bot_id="bot-1",
        bot_name="Bot",
        created_by="creator",
    )
    assert todo.mode is TodoMode.MANUAL
    assert repository.get_todo(todo_id=todo.todo_id).mode is TodoMode.MANUAL


def test_platform_auto_materializes_dsl_stages_idempotently(db):
    from dataclasses import replace
    from datetime import datetime

    from agentclaw.community.core.task.todos.stage_models import (
        TodoStageRecord,
        TodoStageStatus,
    )

    repository = TodoRepository(db)
    todo = repository.create_todo(
        space_id=7,
        title="delegate",
        description="",
        bot_id=None,
        bot_name=None,
        created_by="creator",
        mode=TodoMode.PLATFORM_AUTO,
    )
    repository.bind_product_collet(todo_id=todo.todo_id, product_collet_id=22)
    now = datetime(2026, 12, 12, 8, 0)
    identity = f"dsl_{'1' * 60}"
    stage = TodoStageRecord(
        stage_instance_id=identity,
        todo_id=todo.todo_id,
        template_version_id="platform_auto",
        stage_key="第一棒",
        stage_order=0,
        stage_name="第一棒",
        purpose="接续成语",
        stage_kind="bot",
        executor_binding_key=None,
        executor_subject_type="bot",
        executor_subject_id="bot_1",
        executor_subject_name="bot_1",
        owner_binding_key=None,
        owner_user_id="creator",
        owner_user_name="Creator",
        completion_gate_json="{}",
        status=TodoStageStatus.IN_PROGRESS,
        collab_context_id=None,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=None,
        completed_at=None,
        created_at=now,
        updated_at=now,
    )

    repository.upsert_platform_auto_stages(
        todo_id=todo.todo_id,
        stages=(stage,),
    )
    second = repository.upsert_platform_auto_stages(
        todo_id=todo.todo_id,
        stages=(replace(stage, status=TodoStageStatus.COMPLETED),),
    )

    records = repository.list_stages(todo_id=todo.todo_id)
    assert len(records) == 1
    assert second[0].status is TodoStageStatus.COMPLETED
    assert records[0].stage_key == "第一棒"
    assert (
        repository.list_platform_auto_product_todos_by_statuses(
            statuses=(TodoStatus.NOT_STARTED,),
            limit=10,
        )[0].todo_id
        == todo.todo_id
    )


def test_manual_todos_do_not_use_the_platform_auto_stage_repository(db):
    from datetime import datetime

    from agentclaw.community.core.task.todos.stage_models import (
        TodoStageRecord,
        TodoStageStatus,
    )
    from agentclaw.community.core.task.todos.models import TodoStatus
    import pytest
    from agentclaw.community.core.task.todos.errors import TodoStateConflictError

    repository = TodoRepository(db)
    todo = repository.create_todo(
        space_id=7,
        title="manual",
        description="",
        bot_id="bot-1",
        bot_name="Bot",
        created_by="creator",
    )
    now = datetime(2026, 12, 12, 8, 0)
    identity = f"dsl_{'2' * 60}"
    stage = TodoStageRecord(
        stage_instance_id=identity,
        todo_id=todo.todo_id,
        template_version_id="platform_auto",
        stage_key="stage",
        stage_order=0,
        stage_name="stage",
        purpose="work",
        stage_kind="bot",
        executor_binding_key=None,
        executor_subject_type="bot",
        executor_subject_id="bot_1",
        executor_subject_name="bot_1",
        owner_binding_key=None,
        owner_user_id="creator",
        owner_user_name="Creator",
        completion_gate_json="{}",
        status=TodoStageStatus.NOT_STARTED,
        collab_context_id=None,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=None,
        completed_at=None,
        created_at=now,
        updated_at=now,
    )

    with pytest.raises(TodoStateConflictError):
        repository.upsert_platform_auto_stages(
            todo_id=todo.todo_id,
            stages=(stage,),
        )
    assert (
        repository.list_platform_auto_product_todos_by_statuses(
            statuses=(TodoStatus.NOT_STARTED,),
            limit=10,
        )
        == ()
    )
