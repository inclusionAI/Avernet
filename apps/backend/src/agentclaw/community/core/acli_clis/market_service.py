"""Normalize public CLI catalog entries and isolate catalog failures."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import TypeVar

from agentclaw.community.core.acli_clis.errors import (
    AcliMarketUnavailableError,
    CliMarketEntryNotFoundError,
)
from agentclaw.community.core.acli_clis.protocols import CliMarketEntry, CliMarketPage
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
from agentclaw.community.utils.cli_catalog import (
    catalog_cli_code,
    catalog_text,
    is_public_catalog_entry,
)

logger = get_logger()
_Result = TypeVar("_Result")


class CliMarketService:
    def __init__(self, cli_center: CLICenterPlugin) -> None:
        self._cli_center = cli_center

    async def search_market(
        self,
        *,
        keyword: str = "",
        category: str | None = None,
        sort_by: str | None = None,
        page_no: int = 1,
        page_size: int = 20,
    ) -> CliMarketPage:
        payload = await _query(
            lambda: self._cli_center.get_cli_list(
                keyword=keyword, category=category, sort_by=sort_by,
                page_num=page_no, page_size=page_size,
            )
        )
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise AcliMarketUnavailableError
        rows, total = payload.get("data"), payload.get("total")
        if not isinstance(rows, list) or type(total) is not int or total < len(rows):
            raise AcliMarketUnavailableError
        items = tuple(entry for row in rows if (entry := _entry(row)) is not None)
        return CliMarketPage(items=items, total=total, has_more=page_no * page_size < total)

    async def get_detail(self, cli_code: str) -> CliMarketEntry:
        row = await _query(lambda: self._cli_center.get_cli_detail_by_code(cli_code))
        if row is not None and not isinstance(row, Mapping):
            raise AcliMarketUnavailableError
        entry = _entry(row)
        if entry is None or entry.cli_code != cli_code:
            raise CliMarketEntryNotFoundError(cli_code)
        return entry


async def _query(query: Callable[[], _Result]) -> _Result:
    try:
        return await asyncio.to_thread(query)
    except Exception as error:
        logger.warning("cli_catalog_query_failed error_type=%s", type(error).__name__)
        raise AcliMarketUnavailableError from error


def _entry(row: object) -> CliMarketEntry | None:
    if not isinstance(row, Mapping) or not is_public_catalog_entry(row):
        return None
    code = catalog_cli_code(row)
    if not code:
        return None
    return CliMarketEntry(
        cli_code=code,
        package_name=catalog_text(row, "package_name").strip() or code,
        name=catalog_text(row, "name") or code,
        command=catalog_text(row, "command"),
        description=catalog_text(row, "description"),
        version=catalog_text(row, "version"),
        category=catalog_text(row, "category"),
        author=catalog_text(row, "author"),
        is_public=True,
        readme=catalog_text(row, "readme"),
        released_at=catalog_text(row, "released_at"),
        icon=catalog_text(row, "icon"),
    )
