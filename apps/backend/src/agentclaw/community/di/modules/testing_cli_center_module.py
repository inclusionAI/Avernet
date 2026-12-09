"""Offline CLI catalog binding for tests."""
from __future__ import annotations

from typing import Annotated

from injector import Module, inject, provider, singleton

from agentclaw.community.di.acli_market_config import AcliMarketConfig
from agentclaw.community.di.modules.infrastructure.community.cli_center import (
    build_community_cli_center,
)
from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
from agentclaw.community.plugin_api.http_client import QUALIFIER_GENERAL, HttpClient
from agentclaw.community.plugins.local.cli_center import NoopCLICenterPlugin


class TestingCliCenterModule(Module):
    @singleton
    @provider
    @inject
    def cli_center(
        self,
        config: AcliMarketConfig,
        http_client: Annotated[HttpClient, QUALIFIER_GENERAL],
    ) -> CLICenterPlugin:
        if config.search_url:
            return build_community_cli_center(config, http_client)
        return NoopCLICenterPlugin()
