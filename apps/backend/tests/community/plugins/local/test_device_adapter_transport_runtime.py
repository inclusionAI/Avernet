"""Optional execution runtime must not alter historical cron payload shapes."""

import pytest

from agentclaw.community.plugins.local.device_adapter_transport import (
    InMemoryDeviceAdapterTransport,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"runtime": None}, {"runtime": ""}])
async def test_legacy_cron_omits_unconfigured_execution_runtime(extra):
    transport = InMemoryDeviceAdapterTransport()
    created = await transport.invoke(
        {}, "POST", "/api/cron", body={"name": "legacy", "command": "run", **extra}
    )
    assert "runtime" not in created["data"]["payload"]
    listed = await transport.invoke({}, "GET", "/api/cron")
    assert listed["data"][0]["payload"] == created["data"]["payload"]


@pytest.mark.asyncio
async def test_provider_cron_retains_runtime_and_complete_model_on_partial_update():
    transport = InMemoryDeviceAdapterTransport()
    model = "codex/provider/alpha/vendor/model"
    created = await transport.invoke(
        {}, "POST", "/api/cron",
        body={"name": "provider", "command": "run", "model": model, "runtime": "codex"},
    )
    item = created["data"]
    assert item["payload"]["runtime"] == "codex"
    assert item["payload"]["model"] == model
    updated = await transport.invoke(
        {}, "PUT", f"/api/cron/{item['id']}", body={"name": "renamed"}
    )
    assert updated["data"]["payload"] == item["payload"]
