"""Reusable SQL predicates for Todo list queries."""

from __future__ import annotations

from sqlalchemy import and_, or_

from .models import TodoModel


def keyword_filter(keyword: str):
    pattern = f"%{keyword}%"
    return or_(
        TodoModel.title.ilike(pattern),
        TodoModel.description.ilike(pattern),
        TodoModel.bot_name.ilike(pattern),
    )


def owner_filter(owner_ids: tuple[str, ...]):
    """Match the materialized owner, with a safe legacy created_by fallback.

    Binding rows written by an old instance during a rolling deploy keep
    ``owner_user_id=''`` until the post-rollout backfill; excluding them
    momentarily is safer than guessing a mismatch. Only genuine legacy rows
    without any owner binding may fall back to ``created_by``.
    """

    has_no_owner_binding = ~TodoModel.participant_bindings_json.contains(
        '"key":"todo_owner"', autoescape=True
    )
    return or_(
        TodoModel.owner_user_id.in_(owner_ids),
        and_(
            TodoModel.owner_user_id == "",
            has_no_owner_binding,
            TodoModel.created_by.in_(owner_ids),
        ),
    )
