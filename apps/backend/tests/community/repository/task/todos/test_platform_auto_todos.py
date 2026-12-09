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
from agentclaw.community.core.task.todos.models import TodoMode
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
