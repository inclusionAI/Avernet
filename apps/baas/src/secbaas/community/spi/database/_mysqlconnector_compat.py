"""Compatibility shim for mysql-connector-python's script preprocessor.

mysql-connector-python >= 9.0 runs ``MySQLScriptSplitter`` over every
``cursor.execute`` statement after parameter interpolation.  The splitter is
intended for ``mysql`` CLI scripts using ``DELIMITER`` commands, but its
quote-balance heuristic also scans ordinary string literals.  Its token
splitter treats UTF-8 continuation bytes ``0x80-0x9f`` as control characters,
so text containing ``delimiter`` + whitespace followed by multibyte
punctuation can be truncated and raise ``UnicodeDecodeError`` (or be silently
rewritten) before the query reaches MySQL.

BaaS executes only single parameterized SQL statements through SQLAlchemy and
never sends client-side ``DELIMITER`` scripts.  Marking every statement as
having no script delimiter takes the driver's existing fast path: the
interpolated statement bytes reach the server unchanged, while parameter
binding/escaping is untouched.  This is a narrow compatibility shim around a
driver bug; remove it once mysql-connector-python fixes the splitter or BaaS
switches drivers.
"""

from __future__ import annotations

from secbaas.community.logger import get_logger

logger = get_logger("database")

_PATCHED_ATTR = "_secbaas_script_splitter_disabled"


def disable_mysql_connector_script_splitting() -> None:
    """Make mysql-connector's single-statement fast path unconditional."""
    try:
        from mysql.connector import _scripting
    except ImportError:
        return

    splitter = getattr(_scripting, "MySQLScriptSplitter", None)
    if splitter is None or getattr(splitter, _PATCHED_ATTR, False):
        return

    def _has_no_delimiter(_code: bytes) -> bool:
        return False

    splitter.has_delimiter = staticmethod(_has_no_delimiter)
    setattr(splitter, _PATCHED_ATTR, True)
    logger.info(
        "mysql-connector script splitter disabled for SQLAlchemy single statements"
    )
