"""Community CLI catalog backed by a local registry or configured search."""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
from agentclaw.community.utils.cli_catalog import (
    catalog_cli_code,
    catalog_text,
    is_public_catalog_entry,
)


class CommunityCLICenter(CLICenterPlugin):
    """A local catalog with an optional compatibility source for legacy search."""

    def __init__(
        self,
        registry_config_path: str = "",
        *,
        registry: Sequence[dict[str, Any]] = (),
        search_rows: Callable[[str], list[object]] | None = None,
    ) -> None:
        self._path = registry_config_path
        self._registry = tuple(dict(row) for row in registry)
        self._search_rows = search_rows

    def get_cli_list(
        self,
        *,
        keyword: str = "",
        category: str | None = None,
        sort_by: str | None = None,
        page_num: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        rows = self._visible_rows(keyword)
        if category is not None:
            rows = [row for row in rows if catalog_text(row, "category") == category]
        if sort_by == "name":
            rows.sort(key=lambda row: catalog_text(row, "name").casefold())
        elif sort_by == "released_at":
            rows.sort(key=lambda row: catalog_text(row, "released_at"), reverse=True)
        start = (page_num - 1) * page_size
        return {"success": True, "data": rows[start:start + page_size], "total": len(rows)}

    def get_cli_detail_by_code(self, cli_code: str) -> dict[str, Any] | None:
        return next(
            (row for row in self._visible_rows(cli_code) if catalog_cli_code(row) == cli_code),
            None,
        )

    def get_cli_detail_by_name(self, cli_name: str) -> dict[str, Any] | None:
        return next(
            (row for row in self._visible_rows(cli_name) if catalog_text(row, "name") == cli_name),
            None,
        )

    def _visible_rows(self, keyword: str) -> list[dict[str, Any]]:
        rows = [
            dict(row) for row in self._rows(keyword)
            if isinstance(row, dict) and is_public_catalog_entry(row) and catalog_cli_code(row)
        ]
        if self._search_rows is not None and not self._path and not self._registry:
            # The legacy endpoint defines its own keyword matching.
            return rows
        term = keyword.strip().casefold()
        return [
            row for row in rows
            if any(term in catalog_text(row, key).casefold()
                   for key in ("cli_code", "package_name", "name", "command", "description"))
        ]

    def _rows(self, keyword: str) -> Sequence[object]:
        if self._path:
            rows = json.loads(Path(self._path).read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                raise ValueError("CLI catalog registry must contain a JSON array")
            return rows
        if self._registry:
            return self._registry
        if self._search_rows is not None:
            return self._search_rows(keyword)
        return ()
