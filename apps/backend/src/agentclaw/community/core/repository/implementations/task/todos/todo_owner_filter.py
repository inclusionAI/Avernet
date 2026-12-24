"""Database predicate for filtering Todos by their projected Human owner."""

from __future__ import annotations

import json

from sqlalchemy import and_, case, exists, func, or_, select

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoModel,
)


def todo_owner_filter(db, *, owner_id: str):
    """Match the persisted ``todo_owner`` or the legacy creator fallback."""

    document = case(
        (
            func.json_valid(TodoModel.participant_bindings_json) == 1,
            TodoModel.participant_bindings_json,
        ),
        else_="[]",
    )
    if db.get_bind().dialect.name == "sqlite":
        bindings = (
            func.json_each(document).table_valued("value").alias("todo_owner_bindings")
        )
        has_owner_binding = exists(
            select(1)
            .select_from(bindings)
            .where(func.json_extract(bindings.c.value, "$.key") == "todo_owner")
        )
        matches_owner = exists(
            select(1)
            .select_from(bindings)
            .where(
                func.json_extract(bindings.c.value, "$.key") == "todo_owner",
                func.json_extract(bindings.c.value, "$.subject_type") == "human",
                func.json_extract(bindings.c.value, "$.subject_id") == owner_id,
            )
        )
    else:
        has_owner_binding = func.json_search(
            document, "one", "todo_owner", None, "$[*].key"
        ).isnot(None)
        matches_owner = (
            func.json_contains(
                document,
                json.dumps(
                    {
                        "key": "todo_owner",
                        "subject_type": "human",
                        "subject_id": owner_id,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
            == 1
        )

    return or_(
        matches_owner,
        and_(~has_owner_binding, TodoModel.created_by == owner_id),
    )


def todo_follower_filter(*, todo_id_column, user_id: str, tenant: str, env: str):
    """Match one active follower relation for the projected Todo row."""

    from agentclaw.community.core.repository.implementations.task.todos.models import (
        TodoFollowerModel,
    )
    from agentclaw.community.core.task.todos.follower_models import (
        TodoFollowerStatus,
    )

    return exists(
        select(1)
        .select_from(TodoFollowerModel)
        .where(
            TodoFollowerModel.avernet_tenant == tenant,
            TodoFollowerModel.env == env,
            TodoFollowerModel.todo_id == todo_id_column,
            TodoFollowerModel.user_id == user_id,
            TodoFollowerModel.status == TodoFollowerStatus.ACTIVE.value,
        )
    )


def todo_related_user_filter(
    db,
    *,
    related_user_id: str,
    tenant: str,
    env: str,
):
    """Match the owner binding OR one active follower relation."""

    return or_(
        todo_owner_filter(db, owner_id=related_user_id),
        todo_follower_filter(
            todo_id_column=TodoModel.todo_id,
            user_id=related_user_id,
            tenant=tenant,
            env=env,
        ),
    )
