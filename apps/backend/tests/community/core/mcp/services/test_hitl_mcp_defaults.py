"""Config-side HITL wiring for TeClaw, pinned so it cannot drift silently.

OpenClaw / Claude Code / AiCoding / Hermes defaults are already covered by
``tests/community/core/mcp/test_defaults_per_engine.py``.  This file adds the
TeClaw half — TeClaw ships the HITL stdio server at a different path than the
ARCA images — and records that DSH is not in the HITL roster yet.

These assertions are about platform configuration only.  They are not runtime
evidence that a TeClaw image carries the server or that Hermes can route the
DingTalk answer back to a session.
"""

from __future__ import annotations

import pytest

from agentclaw.community.core.mcp.services._defaults import (
    get_default_mcp_server_codes,
)
from agentclaw.community.core.mcp.services.local_mcp_registry import LocalMCPRegistry


def test_teclaw_has_hitl_in_its_default_mcp_roster():
    assert "hitl" in get_default_mcp_server_codes("teclaw")


@pytest.mark.parametrize("engine", ["deepseek_harness", "moltis"])
def test_engines_outside_the_hitl_roster_stay_out(engine: str):
    assert "hitl" not in get_default_mcp_server_codes(engine)


def test_hitl_local_launch_path_is_engine_specific():
    detail = LocalMCPRegistry().get_mcp_detail("hitl")
    assert detail is not None
    configs = detail["stdioConfigs"]

    default = [cfg for cfg in configs if not cfg.get("engineType")]
    teclaw = [cfg for cfg in configs if cfg.get("engineType") == "teclaw"]
    assert default, "non-teclaw engines need an engine-agnostic launch entry"
    assert teclaw, "teclaw ships the HITL server at its own path"

    assert default[0]["arguments"] == ["/home/admin/hitl/hitl_mcp_server.py"]
    assert teclaw[0]["arguments"] == ["/usr/local/bin/teclaw_hitl_mcp_server.py"]
