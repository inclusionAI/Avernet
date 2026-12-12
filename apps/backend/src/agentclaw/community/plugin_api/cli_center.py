"""Read-only CLI catalog extension point."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from agentclaw.community.plugin_api.base import Plugin


@runtime_checkable
class CLICenterPlugin(Plugin, Protocol):
    """Query public, published catalog entries with canonical CLI identifiers.

    Rows use snake_case keys. Map provider-specific identifiers to `cli_code`
    and preserve the install package separately as `package_name`.
    """

    def get_cli_list(
        self,
        *,
        keyword: str = "",
        category: str | None = None,
        sort_by: str | None = None,
        page_num: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        """Return `success`, page rows in `data`, and the filtered `total`.

        Apply visibility and query filters before paginating the 1-based page.
        Raise on a failed query or return `success=False`.
        """
        ...

    def get_cli_detail_by_code(self, cli_code: str) -> dict[str, Any] | None:
        """Look up a bare CLI code. Return None for a missing entry and raise on failure."""
        ...

    def get_cli_detail_by_name(self, cli_name: str) -> dict[str, Any] | None:
        """Look up a catalog name exactly. Return None for a missing entry and raise on failure."""
        ...
