from __future__ import annotations

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoFollowerModel,
)
from agentclaw.community.core.repository.implementations.task.todos.todo_follower_repository import (
    TodoFollowerRepository,
)
from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
    TodoRepository,
)
from agentclaw.community.core.task.todos.follower_models import (
    TodoFollowerOrigin,
    TodoFollowerStatus,
)
from agentclaw.community.core.task.todos.stage_models import TodoParticipantBinding


def _follow(repository: TodoFollowerRepository, *, todo_id="todo_1", user_id="user_1"):
    return repository.follow(
        todo_id=todo_id,
        user_id=user_id,
        user_name_snapshot="User One",
        origin=TodoFollowerOrigin.MANUAL,
        created_by=user_id,
    )


def test_follow_is_unique_and_idempotent(db) -> None:
    repository = TodoFollowerRepository(db)

    created = _follow(repository)
    repeated = _follow(repository)

    assert created.created is True
    assert repeated.created is False
    assert repeated.restored is False
    assert repeated.follower.status is TodoFollowerStatus.ACTIVE
    with db.orm_session() as session:
        assert session.query(TodoFollowerModel).count() == 1


def test_unfollow_keeps_row_and_follow_restores_same_identity(db) -> None:
    repository = TodoFollowerRepository(db)
    created = _follow(repository)

    canceled = repository.unfollow(todo_id="todo_1", user_id="user_1")

    assert canceled is not None
    assert canceled.status is TodoFollowerStatus.CANCELED
    assert repository.is_following(todo_id="todo_1", user_id="user_1") is False
    assert repository.list_active_followers(todo_id="todo_1") == ()

    restored = _follow(repository)

    assert restored.created is False
    assert restored.restored is True
    assert restored.follower.status is TodoFollowerStatus.ACTIVE
    with db.orm_session() as session:
        rows = session.query(TodoFollowerModel).all()
        assert len(rows) == 1
        assert rows[0].created_by == "user_1"
        assert rows[0].gmt_create is not None
        assert rows[0].gmt_modified is not None
    _ = created


def test_seed_never_revives_a_canceled_relation(db) -> None:
    repository = TodoFollowerRepository(db)
    seeded = repository.seed_follower(
        todo_id="todo_1",
        user_id="user_1",
        user_name_snapshot="User One",
        origin=TodoFollowerOrigin.DIMA_CREATOR,
        created_by="creator_1",
    )
    assert seeded is not None and seeded.created is True

    repository.unfollow(todo_id="todo_1", user_id="user_1")
    repeated = repository.seed_follower(
        todo_id="todo_1",
        user_id="user_1",
        user_name_snapshot="User One",
        origin=TodoFollowerOrigin.DIMA_CREATOR,
        created_by="creator_1",
    )

    assert repeated is None
    follower = repository.get_follower(todo_id="todo_1", user_id="user_1")
    assert follower is not None
    assert follower.status is TodoFollowerStatus.CANCELED
    assert repository.count_active_followers(todo_id="todo_1") == 0


def test_relations_are_scoped_by_environment(db, monkeypatch) -> None:
    repository = TodoFollowerRepository(db)
    monkeypatch.setenv("SERVER_ENV", "pre")
    _follow(repository)
    monkeypatch.setenv("SERVER_ENV", "dev")
    _follow(repository)

    assert repository.count_active_followers(todo_id="todo_1") == 1
    with db.orm_session() as session:
        assert session.query(TodoFollowerModel).count() == 2


def _create_todo(
    repository: TodoRepository,
    *,
    title: str,
    owner_id: str | None = None,
):
    bindings = ()
    if owner_id is not None:
        bindings = (
            TodoParticipantBinding(
                key="todo_owner",
                label="待办负责人",
                subject_type="human",
                subject_id=owner_id,
                subject_name=owner_id,
            ),
        )
    return repository.create_todo(
        space_id=7,
        title=title,
        description="body",
        bot_id="bot_1",
        bot_name="Bot One",
        created_by="creator_1",
        participant_bindings=bindings,
    )


def test_related_user_filter_is_owner_or_active_follower_and_deduplicated(db) -> None:
    todos = TodoRepository(db)
    followers = TodoFollowerRepository(db)
    owned = _create_todo(todos, title="owned", owner_id="user_1")
    followed = _create_todo(todos, title="followed")
    unrelated = _create_todo(todos, title="unrelated", owner_id="user_2")
    _follow(followers, todo_id=followed.todo_id)
    # The owner also follows their own Todo: still one row in the result.
    _follow(followers, todo_id=owned.todo_id)

    related = todos.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        related_user_id="user_1",
        page=1,
        page_size=10,
    )
    owner_only = todos.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        owner_id="user_1",
        page=1,
        page_size=10,
    )
    followed_only = todos.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        follower_user_id="user_1",
        page=1,
        page_size=10,
    )

    assert related.total == 2
    assert {item.todo_id for item in related.items} == {owned.todo_id, followed.todo_id}
    assert owner_only.total == 1
    assert {item.todo_id for item in owner_only.items} == {owned.todo_id}
    assert followed_only.total == 2
    assert unrelated.todo_id not in {item.todo_id for item in related.items}

    followers.unfollow(todo_id=owned.todo_id, user_id="user_1")
    followers.unfollow(todo_id=followed.todo_id, user_id="user_1")
    after_unfollow = todos.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        related_user_id="user_1",
        page=1,
        page_size=10,
    )
    assert after_unfollow.total == 1
    assert after_unfollow.items[0].todo_id == owned.todo_id


def test_follower_filter_does_not_cross_tenant(db) -> None:
    from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

    todos = TodoRepository(db)
    followers = TodoFollowerRepository(db)
    todo = _create_todo(todos, title="tenant scoped")
    with avernet_tenant_scope("tenant_a"):
        _follow(followers, todo_id=todo.todo_id)

    with avernet_tenant_scope("tenant_b"):
        page = todos.list_todos(
            space_id=7,
            keyword=None,
            status=None,
            bot_id=None,
            follower_user_id="user_1",
            page=1,
            page_size=10,
        )
        assert page.total == 0
