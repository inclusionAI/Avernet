"""A non-owner keeps the harness alive but never reserves a new action."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from agentclaw.community.core.config.provider import load_config
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    ColletHarnessRepository,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.task_config.scheduler_owner import CONFIG_NAME
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_state,
)


@pytest.fixture
def pre(monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "pre")
    monkeypatch.setattr(load_config(), "app_name", "agentclaw")


@pytest.mark.asyncio
async def test_harness_skips_both_scans_and_rechecks_before_claim(
    pre, supervised, replanning_configs, monkeypatch
):
    h = supervised
    age_state(h, timedelta(hours=3))
    harness = h.injector.get(ColletHarness)
    repo = h.injector.get(ColletHarnessRepository)
    monkeypatch.setattr(harness, "_clock", lambda: NOW)
    recovery = AsyncMock()
    monkeypatch.setattr(harness, "_mode_recovery", recovery)
    replanning_configs.upsert(
        env="pre",
        config_name=CONFIG_NAME,
        config_type="single_string",
        config_value='"agentclawengine"',
    )
    assert (await harness.run_once())["scanned"] == 0
    recovery.recover_due.assert_not_awaited()
    with actor_context_scope(HARNESS_ACTOR):
        assert repo.claim(h.collet.id, NOW) is None
    monkeypatch.setattr(load_config(), "app_name", "agentclawengine")
    assert (await harness.run_once())["sent"] == 1
    recovery.recover_due.assert_awaited_once()
    h.bot.send_message.assert_awaited_once()
