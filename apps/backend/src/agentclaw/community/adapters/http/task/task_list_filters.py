"""Shared input parsing for the mirrored task-list HTTP read routes."""

from __future__ import annotations

from fastapi import HTTPException

from agentclaw.community.core.repository.protocols.task.core import (
    DEFAULT_TASK_LIST_SORT,
    TASK_LIST_SORT_OPTIONS,
)

MAX_TASK_ID_FILTER_COUNT = 50


def parse_task_ids_filter(task_ids: str | None) -> list[str] | None:
    """Normalize the optional exact ``task_ids`` query filter.

    The parameter is comma-separated and deduplicated. Blank input is invalid
    because an empty ID set would otherwise silently mean "no filter". Keeping
    the limit small protects URL-sized reads and makes the exact-match scope
    predictable.
    """
    if task_ids is None:
        return None
    parsed: list[str] = []
    seen: set[str] = set()
    for token in task_ids.split(","):
        value = token.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        parsed.append(value)
    if not parsed:
        raise HTTPException(
            status_code=400,
            detail="task_ids must contain at least one non-empty task id",
        )
    if len(parsed) > MAX_TASK_ID_FILTER_COUNT:
        raise HTTPException(
            status_code=400,
            detail=f"task_ids accepts at most {MAX_TASK_ID_FILTER_COUNT} unique ids",
        )
    return parsed


def parse_task_sort_by(sort_by: str | None) -> str:
    """Normalize the optional ``sort_by`` query parameter.

    Blank input keeps the historical default (creation time, newest first).
    Unknown values are rejected with 400 instead of silently falling back, so a
    client typo cannot masquerade as the default ordering.
    """
    normalized = (sort_by or "").strip().lower()
    if not normalized:
        return DEFAULT_TASK_LIST_SORT
    if normalized not in TASK_LIST_SORT_OPTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"invalid sort_by: {sort_by}",
        )
    return normalized
