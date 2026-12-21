from __future__ import annotations

from datetime import date, datetime

from agentclaw.community.core.repository.implementations.task.todos.todo_user_action_event_repository import (
    TodoUserActionEventRepository,
)
from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventName,
    TodoUserActionEventRecord,
)


def _event(event_id: str = "evt_1") -> TodoUserActionEventRecord:
    return TodoUserActionEventRecord(
        event_id=event_id,
        event_name=TodoUserActionEventName.DETAIL_VIEW,
        actor_id="149844",
        space_id=7,
        todo_id="todo_1",
        occurred_at=datetime(2026, 12, 21, 8, 30),
        stat_date=date(2026, 12, 21),
    )


def test_append_event_is_idempotent(db) -> None:
    repository = TodoUserActionEventRepository(db)
    event = _event()

    created = repository.append_event(event)
    repeated = repository.append_event(event)

    assert created.created is True
    assert repeated.created is False
    assert repeated.event == event

    with db.orm_session() as session:
        from agentclaw.community.core.repository.implementations.task.todos.user_action_event_models import (
            TodoUserActionEventModel,
        )

        rows = session.query(
            TodoUserActionEventModel.event_id,
            TodoUserActionEventModel.event_name,
            TodoUserActionEventModel.actor_id,
            TodoUserActionEventModel.gmt_create,
            TodoUserActionEventModel.gmt_modified,
        ).all()
        assert len(rows) == 1
        event_id, event_name, actor_id, gmt_create, gmt_modified = rows[0]
        assert event_id == "evt_1"
        assert event_name == TodoUserActionEventName.DETAIL_VIEW.value
        assert actor_id == "149844"
        assert gmt_create is not None
        assert gmt_modified is not None


def test_event_identity_is_scoped_by_environment(db, monkeypatch) -> None:
    repository = TodoUserActionEventRepository(db)
    event = _event("evt_2")

    monkeypatch.setenv("SERVER_ENV", "pre")
    created = repository.append_event(event)
    monkeypatch.setenv("SERVER_ENV", "dev")
    repeated = repository.append_event(event)

    assert created.created is True
    assert repeated.created is True
