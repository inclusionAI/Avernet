"""mysql-connector 脚本预处理器写路径防护。

mysql-connector-python ≥ 9.0（含 26.x）的 ``cursor.execute`` 会先把参数插值进
语句，再对**整条语句文本**执行 MySQL 脚本预处理器
（``_scripting.split_multi_statement``）。语句文本里出现字面子串
``delimiter`` + 空白、且其引号平衡启发式被 JSON/成段文本意外满足时，预处理器
把该词当客户端 ``DELIMITER`` 命令，并把其后 token 当新分隔符：

- token 按字节类 ``[\\s\\x00-\\x1f\\x7f-\\x9f]`` 切分，UTF-8 续字节
  0x80-0x9F 被误当控制字节，多字节字符（``…``/``—`` 等 0xE2 前导）被截断
  成 ``b"\\xe2"``，``_split_statement`` 随即严格 ``decode("utf-8")`` 抛出
  ``UnicodeDecodeError: 'utf-8' codec can't decode byte 0xe2 in position 0:
  unexpected end of data``，异常穿透 ORM 使流式 run 终败（可由真实驱动的
  ``split_multi_statement`` 以同一语句形态确定性复现）；
- 即便侥幸不抛异常，预处理器也会从语句里**摘除** ``DELIMITER`` 短语并按新
  分隔符重切，INSERT/UPDATE 文本被静默改写，服务端收到损坏的 SQL（1064）或
  落库内容缺失短语。

防护取"写入前主动阻断"：在内容承载的 ORM 写字段进入语句前，于
``delimiter`` 与其后续空白之间插入 U+200C（ZWNJ，零宽不可见、不参与分词，
正常渲染语义不变），破坏 ``DELIMITER_PATTERN`` 的邻接匹配，使预处理器
``has_delimiter`` 判否并走原样快路径。该改写：

- 对不含 ``delimiter``+空白的正常内容为逐字节零改动（正则不命中即原样返回）；
- 含触发词且被预处理器命中的内容今天会失败或被静默损坏，改写后以一个不可见
  U+200C 换来写入成功与内容保全；引号平衡启发式未命中时该内容本可正常入库，
  属保守过度改写中已接受的可见面（子串与大小写口径与 connector 保持一致）。

connector 在参数化执行与 C 扩展 cursor 下同样跑到该预处理器，因此防护位置
取内容值本身（repository 写边界），与驱动/方言无关。

注意：本函数按 connector 语义做**子串**匹配（"MyDelimiter"/"redelimiter"
同样会触发 connector，故同样被阻断，属保守过度匹配）；大小写不敏感；空白为
单个 ``\\s``（对其余空白留待下一轮匹配）。
"""

from __future__ import annotations

import re
from typing import overload

_DELIMITER_WS_RE = re.compile(r"(?i)(delimiter)(\s)")


@overload
def neutralize_mysql_script_delimiter_trigger(text: str) -> str: ...


@overload
def neutralize_mysql_script_delimiter_trigger(text: None) -> None: ...


def neutralize_mysql_script_delimiter_trigger(text: str | None) -> str | None:
    """在 ``delimiter`` 与其后续空白之间插入 ZWNJ 以阻断预处理触发词。

    不含触发词时返回原字符串对象；None/空串原样返回。
    """
    if not text:
        return text
    return _DELIMITER_WS_RE.sub("\\1\u200c\\2", text)


__all__ = ["neutralize_mysql_script_delimiter_trigger"]
