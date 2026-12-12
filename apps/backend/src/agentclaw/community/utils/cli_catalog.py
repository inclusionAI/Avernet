"""Shared CLI catalog identifiers and visibility rules."""
from __future__ import annotations

import re
from collections.abc import Mapping

CLI_CODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
CLI_CODE_MAX_LENGTH = 256
_CLI_CODE = re.compile(CLI_CODE_PATTERN)
_SCOPED_PACKAGE = re.compile(r"@[A-Za-z0-9][A-Za-z0-9._-]*/([^/]+)")


def catalog_text(row: Mapping[str, object], field: str) -> str:
    value = row.get(field)
    return value if isinstance(value, str) else ""


def catalog_cli_code(row: Mapping[str, object]) -> str:
    """Resolve a bare code from an explicit code, package, or legacy name."""
    code = next(
        (value for key in ("cli_code", "package_name", "name")
         if (value := catalog_text(row, key).strip())),
        "",
    )
    scoped = _SCOPED_PACKAGE.fullmatch(code)
    if scoped:
        code = scoped[1]
    if len(code) <= CLI_CODE_MAX_LENGTH and _CLI_CODE.fullmatch(code):
        return code
    return ""


def is_public_catalog_entry(row: Mapping[str, object]) -> bool:
    # Legacy rows from the published-only search omit these fields.
    return row.get("is_public", True) is True and row.get("status", "published") == "published"
