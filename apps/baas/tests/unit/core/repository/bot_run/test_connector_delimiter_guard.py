"""bot_run / bot_run_interaction：connector 触发词阻断改写的落库行为单测。

message/result/error/payload 等自由文本字段入库前统一做 ZWNJ 阻断；
正常内容逐字节不变（机制见 connector_write_guard 模块说明）。
"""

from __future__ import annotations

import json

import pytest

import secbaas.community.core.repository.bot_run._orm_model  # noqa: F401
from secbaas.community.core.database import DatabaseManager
from secbaas.community.core.repository.bot_run import OrmBotRunRepository
from secbaas.community.plugins.database.sqlite.sqlite_orm import SqliteOrmPlugin


@pytest.fixture
def repository() -> OrmBotRunRepository:
    plugin = SqliteOrmPlugin("sqlite:///:memory:")
    plugin.create_all()
    database = DatabaseManager()
    database.init_plugin(plugin)
    return OrmBotRunRepository(database=database)


def _seed_run(repository: OrmBotRunRepository, run_id: str) -> None:
    repository.insert_run(
        run_id=run_id,
        bot_id="bot-1",
        api_key_prefix="ak-1",
        message_long="seed",
        metadata=None,
    )


def test_insert_run_neutralizes_message_and_metadata(repository) -> None:
    message = "please run delimiter —x\nfor me"
    metadata = {"directive": "delimiter …"}
    repository.insert_run(
        run_id="run-1",
        bot_id="bot-1",
        api_key_prefix="ak-1",
        message_long=message,
        metadata=metadata,
    )
    record = repository.get_by_run_id("run-1")
    assert record.message_long == "please run delimiter\u200c —x\nfor me"
    assert record.message == ("please run delimiter\u200c —x\nfor me")[:256]
    assert record.metadata == {"directive": "delimiter\u200c …"}


def test_insert_run_normal_content_unchanged(repository) -> None:
    """负向反例：无触发词的请求消息逐字节原样落库。"""
    message = "普通中文内容：你好世界 done; 'quotes' and `ticks` plain"
    metadata = {"k": "v"}
    repository.insert_run(
        run_id="run-2",
        bot_id="bot-1",
        api_key_prefix="ak-1",
        message_long=message,
        metadata=metadata,
    )
    record = repository.get_by_run_id("run-2")
    assert record.message_long == message
    assert record.metadata == {"k": "v"}


def test_update_result_neutralizes_content_and_extra(repository) -> None:
    _seed_run(repository, "run-3")
    content = "final answer: delimiter —x"
    extra = {"session_id": "sid-1", "note": "delimiter …"}
    repository.update_result("run-3", content, extra)
    record = repository.get_by_run_id("run-3")
    assert record.status == "COMPLETED"
    assert record.result_content_long == "final answer: delimiter\u200c —x"
    assert record.result_content == "final answer: delimiter\u200c —x"[:256]
    assert record.result_extra == {"session_id": "sid-1", "note": "delimiter\u200c …"}


@pytest.mark.parametrize(
    ("method", "expected_stored"),
    [
        ("update_error", "failed: delimiter\u200c —x"),
        ("update_rate_limit", "limited: delimiter\u200c …"),
        ("update_timeout", "timeout: delimiter\u200c —x"),
        ("update_aborted", "aborted: delimiter\u200c —x"),
    ],
)
def test_terminal_error_paths_neutralize_error_text(
    repository, method, expected_stored
) -> None:
    """四条终态写路径的 error 文本统一做触发词阻断。"""
    texts = {
        "update_error": "failed: delimiter —x",
        "update_rate_limit": "limited: delimiter …",
        "update_timeout": "timeout: delimiter —x",
        "update_aborted": "aborted: delimiter —x",
    }
    statuses = {
        "update_error": "FAILED",
        "update_rate_limit": "RATE_LIMIT",
        "update_timeout": "TIME_OUT",
        "update_aborted": "ABORTED",
    }
    run_id = f"run-{method}"
    _seed_run(repository, run_id)
    getattr(repository, method)(run_id, texts[method])
    record = repository.get_by_run_id(run_id)
    assert record.status == statuses[method]
    assert record.error == expected_stored


def test_begin_abort_neutralizes_reason(repository) -> None:
    """begin_abort 的 reason 与 update_aborted 同口径做触发词阻断。"""
    _seed_run(repository, "run-begin-abort")
    repository.begin_abort("run-begin-abort", "aborted by owner: delimiter —x")
    record = repository.get_by_run_id("run-begin-abort")
    assert record.status == "ABORTED"
    assert record.error == "aborted by owner: delimiter\u200c —x"
    assert record.result_extra["abort_requires_engine"] is False


def test_interaction_payload_dump_neutralizes_trigger() -> None:
    """bot_run_interaction 的 payload 经 _dump 统一阻断（引擎/用户自由文本）。"""
    from secbaas.community.core.repository.bot_run_interaction._orm_repository import (
        _dump,
    )

    class _Payload:
        @staticmethod
        def to_dict():
            return {"prompt": "allow: delimiter —x"}

    dumped = _dump(_Payload())
    assert dumped == '{"prompt":"allow: delimiter\u200c —x"}'
    assert json.loads(dumped) == {"prompt": "allow: delimiter\u200c —x"}
