from __future__ import annotations

import pytest

import secbaas.community.core.repository.bot_run_queue_chunk._orm_model  # noqa: F401
from secbaas.community.core.database import DatabaseManager
from secbaas.community.core.repository.bot_run_queue_chunk import (
    OrmBotRunQueueChunkRepository,
)
from secbaas.community.plugins.database.sqlite.sqlite_orm import SqliteOrmPlugin


@pytest.fixture
def repository() -> OrmBotRunQueueChunkRepository:
    plugin = SqliteOrmPlugin("sqlite:///:memory:")
    plugin.create_all()
    database = DatabaseManager()
    database.init_plugin(plugin)
    return OrmBotRunQueueChunkRepository(database=database)


def test_duplicate_sequence_reports_lost_insert(repository) -> None:
    first = repository.insert_chunk(
        run_id="run-123",
        seq=1,
        chunk_type="A2A_TASK",
        content='{"state":"SUBMITTED"}',
    )
    second = repository.insert_chunk(
        run_id="run-123",
        seq=1,
        chunk_type="A2A_CANCEL",
        content='{"state":"CANCELED"}',
    )

    assert first is True
    assert second is False
    assert repository.get_max_seq("run-123") == 1
    chunks = repository.get_chunks_after("run-123", 0)
    assert len(chunks) == 1
    assert chunks[0].chunk_type == "A2A_TASK"
