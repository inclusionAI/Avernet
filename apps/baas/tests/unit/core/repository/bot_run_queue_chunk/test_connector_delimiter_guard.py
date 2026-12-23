"""bot_run_queue_chunk：connector 触发词阻断改写的落库行为单测。

内容含 ``delimiter``+空白时 mysql-connector 预处理器可崩溃/静默改写
（机制见 connector_write_guard 模块说明）。repository 在入库前做 ZWNJ 阻断；
正常内容逐字节不变。
"""

from __future__ import annotations

import pytest

import secbaas.community.core.repository.bot_run_queue_chunk._orm_model  # noqa: F401
from secbaas.community.core.database import DatabaseManager
from secbaas.community.core.repository.bot_run_queue_chunk._orm_repository import (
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


def test_insert_chunk_neutralizes_trigger_content(repository) -> None:
    content = "please run delimiter —x\nfor me"
    metadata = '{"note": "delimiter …"}'
    inserted = repository.insert_chunk(
        run_id="run-guard-1",
        seq=1,
        chunk_type="delta",
        content=content,
        metadata=metadata,
    )
    assert inserted is True
    stored = repository.get_chunks_after("run-guard-1", 0)[0]
    # 落库内容 = 原文仅在触发词后插入手写期望的 U+200C；其余逐字节不变
    assert stored.content == "please run delimiter\u200c —x\nfor me"
    assert stored.metadata == '{"note": "delimiter\u200c …"}'
    assert stored.content.replace("\u200c", "") == content


def test_insert_chunk_normal_content_unchanged(repository) -> None:
    """负向反例：无触发词的正常内容（中文/emoji/引号）逐字节原样落库。"""
    content = "普通中文 🚀 with 'quotes' and `ticks`; answer: 42"
    metadata = '{"stream": "assistant", "n": 7}'
    inserted = repository.insert_chunk(
        run_id="run-guard-2",
        seq=1,
        chunk_type="agent",
        content=content,
        metadata=metadata,
    )
    assert inserted is True
    stored = repository.get_chunks_after("run-guard-2", 0)[0]
    assert stored.content == content
    assert stored.metadata == metadata


def test_insert_chunk_empty_content_passthrough(repository) -> None:
    assert repository.insert_chunk(
        run_id="run-guard-3", seq=1, chunk_type="final", content=None, metadata=None
    )
    assert repository.get_chunks_after("run-guard-3", 0)[0].content is None
