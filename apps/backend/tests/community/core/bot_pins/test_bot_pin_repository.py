"""Execution-level coverage for the ``ac_bot_pin`` ORM repository.

The service/endpoint suites use an in-memory fake, so they cannot prove the
real SQL path: ordering, the five-entry ceiling, idempotent re-pin, delete on
unpin, and per-user/per-scope isolation. This file drives ``BotPinRepository``
against a real SQLite schema.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.bot_pins.errors import BotPinLimitExceededError
from agentclaw.community.core.bot_pins.repository.sql import BotPinRepository

import agentclaw.community.core.bot_pins.repository.models  # noqa: F401  (register table)

_ENV = "test"
_SCOPE = "conversation:managed"


class InMemorySqliteDB:
    def __init__(self) -> None:
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        self._factory = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def orm_session(self):
        session = self._factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    transactional_orm_session = orm_session


@pytest.fixture
def repository() -> BotPinRepository:
    return BotPinRepository(InMemorySqliteDB())


def _pin(repo: BotPinRepository, bot_id: str, *, user_id: str = "u1", scope: str = _SCOPE):
    return repo.set_pin(
        user_id=user_id,
        scope=scope,
        bot_id=bot_id,
        pinned=True,
        env=_ENV,
        max_pins=5,
    )


def test_repository_enforces_cap_and_is_idempotent(repository: BotPinRepository) -> None:
    records = [_pin(repository, f"bot-{index}") for index in range(5)]
    assert [record.sort_order for record in records] == [1, 2, 3, 4, 5]  # insertion order (write results)

    with pytest.raises(BotPinLimitExceededError):
        _pin(repository, "bot-5")

    # Re-pinning an existing row is idempotent: same row, same order, no new row.
    again = _pin(repository, "bot-0")
    assert again is not None
    assert again.sort_order == 1
    listed = repository.list_pins(user_id="u1", scope=_SCOPE, env=_ENV)
    assert [record.bot_id for record in listed] == [f"bot-{index}" for index in range(4, -1, -1)]

    # Unpinning deletes the row and frees the ceiling slot.
    assert repository.set_pin(
        user_id="u1", scope=_SCOPE, bot_id="bot-0", pinned=False, env=_ENV, max_pins=5
    ) is None
    assert [record.bot_id for record in repository.list_pins(user_id="u1", scope=_SCOPE, env=_ENV)] == [
        "bot-4",
        "bot-3",
        "bot-2",
        "bot-1",
    ]
    _pin(repository, "bot-5")
    assert [record.bot_id for record in repository.list_pins(user_id="u1", scope=_SCOPE, env=_ENV)] == [
        "bot-5",
        "bot-4",
        "bot-3",
        "bot-2",
        "bot-1",
    ]

    # Unpinning an absent pin stays idempotent instead of raising.
    assert repository.set_pin(
        user_id="u1", scope=_SCOPE, bot_id="missing", pinned=False, env=_ENV, max_pins=5
    ) is None


def test_newest_pin_sorts_first(repository: BotPinRepository) -> None:
    # Exact requirement example: pin 1 first, then pin 5 -> 5, 1.
    _pin(repository, "bot-1")
    _pin(repository, "bot-5")
    assert [record.bot_id for record in repository.list_pins(user_id="u1", scope=_SCOPE, env=_ENV)] == [
        "bot-5",
        "bot-1",
    ]


def test_repository_isolates_users_scopes_and_env(repository: BotPinRepository) -> None:
    _pin(repository, "bot-1")
    _pin(repository, "bot-2", user_id="u2")
    _pin(repository, "bot-3", scope="space:12")

    assert [record.bot_id for record in repository.list_pins(user_id="u1", scope=_SCOPE, env=_ENV)] == ["bot-1"]
    assert [record.bot_id for record in repository.list_pins(user_id="u2", scope=_SCOPE, env=_ENV)] == ["bot-2"]
    assert [record.bot_id for record in repository.list_pins(user_id="u1", scope="space:12", env=_ENV)] == ["bot-3"]
    # A different environment never sees another environment's preferences.
    assert repository.list_pins(user_id="u1", scope=_SCOPE, env="prod") == []
