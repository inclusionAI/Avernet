"""The existing Backend lifespan is the only dispatch host on this lane."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace

import pytest
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.di.evolution_dispatch import EvolutionDispatcher
from agentclaw.community.utils.env_utils import get_current_env


@pytest.mark.asyncio
async def test_dispatch_starts_only_on_approved_lane_and_drains_before_close(
    world, monkeypatch
):
    dispatcher = world.get(EvolutionDispatcher)
    assert dispatcher is world.get(EvolutionDispatcher)
    # Other Backend deployments do not require secrets or ARCA.
    await dispatcher.startup()
    assert dispatcher.task is None
    config = replace(
        EvolutionControlConfig(),
        catalog_source="backend",
        builtin_data_tenant="test",
        smoke_env="pre",
        smoke_entity="entity",
        smoke_bot="bot",
        smoke_strategy_image="registry.test/strategy@sha256:" + "1" * 64,
        smoke_evaluator_image="registry.test/eval@sha256:" + "2" * 64,
    )
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.setattr(dispatcher, "config", config)
    await dispatcher.startup()
    assert dispatcher.task is None
    monkeypatch.setenv("SERVER_ENV", "pre")
    assert get_current_env() == config.smoke_env
    started, release = asyncio.Event(), asyncio.Event()
    history = []

    @contextmanager
    def open_arca(*, meeting_model):
        history.append("open")
        try:
            yield "remote"
        finally:
            history.append("close")

    async def dispatch(remote):
        assert remote == "remote"
        started.set()
        await release.wait()
        history.append("finished")
        return True

    monkeypatch.setattr("avernet_evolution.plugins.arca_agent.open_arca", open_arca)
    monkeypatch.setattr(dispatcher, "dispatch_once", dispatch)
    await dispatcher.startup()
    await dispatcher.startup()
    await asyncio.wait_for(started.wait(), timeout=2)
    shutdown = asyncio.create_task(dispatcher.shutdown())
    await asyncio.wait_for(dispatcher.stop.wait(), timeout=2)
    assert not shutdown.done()
    release.set()
    await asyncio.wait_for(shutdown, timeout=2)
    assert history == ["open", "finished", "close"] and dispatcher.task is None
