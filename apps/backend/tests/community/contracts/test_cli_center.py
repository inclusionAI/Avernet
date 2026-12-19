"""CLI catalog plugin conformance through the DI-wired market service."""
from __future__ import annotations

import json

import pytest

from agentclaw.community.api.cli_market_service import (
    CliMarketEntryNotFoundError,
    CliMarketServiceProtocol,
)
from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
from agentclaw.community.plugins.community.cli_center import CommunityCLICenter


@pytest.mark.asyncio
async def test_market_service_reads_canonical_detail(world) -> None:
    center = world.get(CLICenterPlugin)
    center.set_response(
        "get_cli_detail_by_code", {"name": "Inspect", "package_name": "@example/inspect-cli"},
    )
    service = world.get(CliMarketServiceProtocol)

    detail = await service.get_detail("inspect-cli")

    assert (detail.cli_code, detail.package_name, detail.name) == (
        "inspect-cli", "@example/inspect-cli", "Inspect",
    )
    assert center.calls_to("get_cli_detail_by_code")[0].args == ("inspect-cli",)


@pytest.mark.asyncio
async def test_market_service_hides_unpublished_detail(world) -> None:
    center = world.get(CLICenterPlugin)
    center.set_response("get_cli_detail_by_code", {"name": "draft-cli", "status": "draft"})
    service = world.get(CliMarketServiceProtocol)

    with pytest.raises(CliMarketEntryNotFoundError):
        await service.get_detail("draft-cli")

    assert center.calls_to("get_cli_detail_by_code")


@pytest.mark.asyncio
async def test_community_market_defaults_to_an_empty_catalog(community_world) -> None:
    service = community_world.get(CliMarketServiceProtocol)

    page = await service.search_market()

    assert (page.items, page.total, page.has_more) == ((), 0, False)
    with pytest.raises(CliMarketEntryNotFoundError):
        await service.get_detail("missing-cli")


def test_community_registry_can_resolve_an_exact_name(tmp_path) -> None:
    registry = tmp_path / "catalog.json"
    registry.write_text(
        json.dumps([{"name": "Inspect", "package_name": "@example/inspect-cli"}]),
        encoding="utf-8",
    )
    center = CommunityCLICenter(registry_config_path=str(registry))

    assert center.get_cli_detail_by_name("Inspect") == {
        "name": "Inspect", "package_name": "@example/inspect-cli",
    }
    assert center.get_cli_detail_by_name("inspect-cli") is None
