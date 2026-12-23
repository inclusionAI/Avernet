"""connector_write_guard：mysql-connector 脚本预处理器触发词防护的单测。

分两层：
1. 纯函数层 —— 阻断改写的精确行为与「正常内容零改动」负向反例；
2. 真实驱动层 —— 用锁定的 mysql-connector-python（26.7.0，主依赖）自身的
   ``_scripting.split_multi_statement`` 复现缺陷
   （'utf-8' codec can't decode byte 0xe2 in position 0: unexpected end of data），
   并证明阻断改写后的语句走原样快路径、既不崩溃也不被静默改写。

驱动级用例按当前锁定版本的行为固定（driver-version-pinned）：官方修复该缺陷
之日，这些特征化断言需要随升级一并更新。
"""

from __future__ import annotations

import pytest

from secbaas.community.core.repository.connector_write_guard import (
    neutralize_mysql_script_delimiter_trigger,
)

# 驱动在缺陷形态下抛出的错误原文（与真实驱动行为逐字一致，由下方复现用例固定）。
PROD_ERROR_TEXT = (
    "'utf-8' codec can't decode byte 0xe2 in position 0: unexpected end of data"
)


def _insert_sql(content: str) -> bytes:
    """按 SQLAlchemy 参数内联后 mysql-connector 收到的形态构造 INSERT 文本。"""
    escaped = content.replace("'", "''")
    return (
        "INSERT INTO baas_bot_run_queue_chunk (run_id, seq, chunk_type, content, "
        f"metadata) VALUES ('run-1', 1, 'agent', '{escaped}', NULL)"
    ).encode()


def _split(sql: bytes) -> bytes:
    from mysql.connector import _scripting

    return next(_scripting.split_multi_statement(sql))["mappable_stmt"]


# ---------------------------------------------------------------------------
# 纯函数层
# ---------------------------------------------------------------------------


def test_neutralizer_is_noop_for_normal_content() -> None:
    """负向反例：无触发词的正常内容（含中文/emoji/标点）零改动并返回原对象。"""
    normal = "普通中文内容 🚀 em-dash—/ellipsis… done; 'quoted' `tick`"
    result = neutralize_mysql_script_delimiter_trigger(normal)
    assert result is normal


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # 单次、多空白形态
        ("a delimiter b", "a delimiter\u200c b"),
        ("a delimiter\tb", "a delimiter\u200c\tb"),
        ("a delimiter\nb", "a delimiter\u200c\nb"),
        # 大小写不敏感
        ("a DELIMITER b", "a DELIMITER\u200c b"),
        ("a Delimiter b", "a Delimiter\u200c b"),
        # 全部出现点都阻断
        ("x delimiter a; delimiter b", "x delimiter\u200c a; delimiter\u200c b"),
        # connector 语义为子串匹配，"MyDelimiter "同样触发，故同样被阻断
        ("MyDelimiter x", "MyDelimiter\u200c x"),
        # "delimiter"后无空白不触发，保持原样
        ("a delimiter;b unchanged", "a delimiter;b unchanged"),
    ],
)
def test_neutralizer_breaks_delimiter_adjacency(given: str, expected: str) -> None:
    assert neutralize_mysql_script_delimiter_trigger(given) == expected


def test_neutralizer_preserves_all_other_bytes() -> None:
    """改写仅插入手写期望的 U+200C，其余逐字节不变。"""
    given = "pre delimiter … post 红色🚀end"
    result = neutralize_mysql_script_delimiter_trigger(given)
    assert result.replace("\u200c", "") == given
    assert result.count("\u200c") <= given.count("delimiter")


def test_neutralizer_none_and_empty_passthrough() -> None:
    assert neutralize_mysql_script_delimiter_trigger(None) is None
    assert neutralize_mysql_script_delimiter_trigger("") == ""


# ---------------------------------------------------------------------------
# 真实驱动层（driver-version-pinned to 26.7.0）
# ---------------------------------------------------------------------------


def test_splitter_crash_characterization_real_driver() -> None:
    """线上缺陷复现：原始内容触发 connector 预处理器精确抛出线上错误。"""
    content = "run migration: delimiter —x\nsee DELIMITER to split\nrows"
    with pytest.raises(UnicodeDecodeError) as excinfo:
        _split(_insert_sql(content))
    assert str(excinfo.value) == PROD_ERROR_TEXT


def test_splitter_silent_corruption_characterization_real_driver() -> None:
    """不抛错的一类：语句被预处理静默改写（内容缺短语/被重切）。"""
    content = "use DELIMITER to split\nrows"
    stmt = _insert_sql(content)
    mangled = _split(stmt)
    assert mangled != stmt


def test_neutralized_statement_passes_real_splitter_unchanged() -> None:
    """阻断后的语句经真实预处理器：不抛错、既不重切也不改写（快路径原样）。"""
    content = neutralize_mysql_script_delimiter_trigger(
        "run migration: delimiter —x\nsee DELIMITER to split\nrows"
    )
    stmt = _insert_sql(content)
    assert _split(stmt) == stmt


def test_neutralized_statement_multi_occurrence_and_caps_safe() -> None:
    """多次触发/全大写/子串触发：阻断后均不再命中预处理器。"""
    raw = (
        "d1: delimiter —x; d2: DELIMITER\t中; d3: delimiter\ny; d4: MyDelimiter … tail"
    )
    content = neutralize_mysql_script_delimiter_trigger(raw)
    stmt = _insert_sql(content)
    assert _split(stmt) == stmt


def test_guarded_chunk_content_end_to_end_with_real_splitter() -> None:
    """端到端性质：能击落驱动的原文经阻断后可安全执行（去掉阻断则翻红）。"""
    raw = "please run delimiter —x\nfor me"
    # 原文必须在真实驱动上崩溃（防止本用例退化为不动点自证）
    with pytest.raises(UnicodeDecodeError):
        _split(_insert_sql(raw))
    stored = neutralize_mysql_script_delimiter_trigger(raw)
    stmt = _insert_sql(stored)
    assert _split(stmt) == stmt
