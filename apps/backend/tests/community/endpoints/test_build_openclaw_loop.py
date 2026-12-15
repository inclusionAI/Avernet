"""Exercise the real OpenClaw stage writer from an active HTTP event loop."""

import asyncio
from types import SimpleNamespace

import pytest

from agentclaw.community.adapters.http.service_bot.router_build import build_bot
from agentclaw.community.adapters.http.service_bot.schemas import BotBuildRequest
from agentclaw.community.core.service_bot.services.bot_build_service import (
    BotBuildService,
)


@pytest.mark.asyncio
async def test_build_runs_stage_writer_outside_request_loop(tmp_path):
    request_loop = asyncio.get_running_loop()

    class Channels:
        async def generate_openclaw_configs(self, *, bot_id, owner_id):
            assert asyncio.get_running_loop() is not request_loop
            return SimpleNamespace(verify='{"enabled":true}')

    class Build:
        def build(self, *, bot, version):
            service = BotBuildService.__new__(BotBuildService)
            service._channel_service = Channels()
            ok = service._generate_openclaw_stage_configs(
                bot_id=bot["bot_id"], owner_id=bot["owner_id"], target_dir=tmp_path
            )
            return {"success": ok, "openclaw_configs_success": ok, "version": version}

    result = await build_bot(
        req=BotBuildRequest(bot_id="bot_test", version="v1"),
        user=SimpleNamespace(staffId="owner"),
        bot_service=SimpleNamespace(
            get_bot=lambda bot_id, user_id: {"bot_id": bot_id, "owner_id": user_id}
        ),
        build_service=Build(),
    )
    assert result.success
    assert result.data == {
        "success": True,
        "openclaw_configs_success": True,
        "version": "v1",
    }
    assert (tmp_path / "openclaw_verify.json").read_text() == '{"enabled":true}'
