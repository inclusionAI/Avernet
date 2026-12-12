"""Local CLI catalog test double with an empty default."""
from __future__ import annotations

from typing import Any

from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
from agentclaw.community.plugin_api.impl_registry import Flavor, Mode, plugin_impl
from agentclaw.community.plugins.local._mock_seam import MockSeam


@plugin_impl(mode=Mode.LOCAL, flavor=Flavor.NOOP, rationale="Empty local CLI catalog")
class NoopCLICenterPlugin(MockSeam, CLICenterPlugin):
    def get_cli_list(
        self,
        *,
        keyword: str = "",
        category: str | None = None,
        sort_by: str | None = None,
        page_num: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        return {"success": True, "data": [], "total": 0}

    def get_cli_detail_by_code(self, cli_code: str) -> dict[str, Any] | None:
        return None

    def get_cli_detail_by_name(self, cli_name: str) -> dict[str, Any] | None:
        return None
