"""Community CLI catalog binding and legacy-search compatibility."""
from __future__ import annotations

from typing import Annotated

from injector import Module, inject, provider, singleton

from agentclaw.community.core.acli_clis.market import AcliMarketSearch
from agentclaw.community.di.acli_market_config import AcliMarketConfig
from agentclaw.community.di.modules.config_module import _block
from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
from agentclaw.community.plugin_api.http_client import QUALIFIER_GENERAL, HttpClient
from agentclaw.community.plugins.community.cli_center import CommunityCLICenter


def build_community_cli_center(
    config: AcliMarketConfig, http_client: HttpClient, *, registry_config_path: str = "",
) -> CommunityCLICenter:
    search_rows = None
    if config.search_url:
        search_rows = AcliMarketSearch(http_client=http_client, search_url=config.search_url).search_rows
    return CommunityCLICenter(registry_config_path, search_rows=search_rows)


class CommunityCliCenterModule(Module):
    @singleton
    @provider
    @inject
    def cli_center(
        self,
        config: AcliMarketConfig,
        http_client: Annotated[HttpClient, QUALIFIER_GENERAL],
    ) -> CLICenterPlugin:
        path = _block("cli_center").get("registry_config_path", "")
        return build_community_cli_center(
            config, http_client, registry_config_path=path if isinstance(path, str) else "",
        )
