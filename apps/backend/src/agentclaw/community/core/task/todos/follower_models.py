"""Transport-agnostic Todo follower records and state facts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

MAX_FOLLOWER_USER_ID_LENGTH = 256
MAX_FOLLOWER_USER_NAME_LENGTH = 256
MAX_FOLLOWER_ORIGIN_LENGTH = 32


class TodoFollowerOrigin(StrEnum):
    """Why the follower relation exists."""

    MANUAL = "manual"
    DIMA_CREATOR = "dima_creator"
    DIMA_PARTICIPANT = "dima_participant"
    OWNER = "owner"


class TodoFollowerStatus(StrEnum):
    """Persisted lifecycle of a follower relation.

    Relations are never physically deleted; canceling keeps the row so a later
    follow can restore the same identity instead of inserting a duplicate.
    """

    ACTIVE = "active"
    CANCELED = "canceled"


@dataclass(frozen=True)
class TodoFollowerRecord:
    """One user's follow relation with one Todo."""

    todo_id: str
    user_id: str
    user_name_snapshot: str
    origin: TodoFollowerOrigin
    status: TodoFollowerStatus
    created_by: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TodoFollowerUpsertResult:
    """Outcome of an idempotent follow/seed write."""

    follower: TodoFollowerRecord
    created: bool
    restored: bool = False


@dataclass(frozen=True)
class TodoFollowerState:
    """Caller-relative follower facts for one Todo."""

    todo_id: str
    user_id: str
    is_following: bool
    is_owner: bool
    is_related: bool
    follower_count: int


__all__ = [
    "MAX_FOLLOWER_ORIGIN_LENGTH",
    "MAX_FOLLOWER_USER_ID_LENGTH",
    "MAX_FOLLOWER_USER_NAME_LENGTH",
    "TodoFollowerOrigin",
    "TodoFollowerRecord",
    "TodoFollowerState",
    "TodoFollowerStatus",
    "TodoFollowerUpsertResult",
]
