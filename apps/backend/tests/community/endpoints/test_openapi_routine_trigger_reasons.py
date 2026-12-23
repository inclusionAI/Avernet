"""Real HTTP/relay coverage for declined trigger business reasons."""

import logging

import pytest

from tests.community.endpoints.test_openapi_routine_targets import BASE, headers, seed_recording_runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "online"])
@pytest.mark.parametrize("reason,expected", [
    ("already-running", "already-running"),
    ("not-due", "not-due"),
    ("invalid-spec", "invalid-spec"),
    ("cron_api_timeout", "cron_api_timeout"),
    ("private provider detail", "cron_api_failed"),
])
async def test_declined_trigger_reason_survives_real_http(world, async_client, caplog, stage, reason, expected):
    _, transport = seed_recording_runtime(world)
    transport.extensions = {"status": "", "ran": False, "reason": reason}
    with caplog.at_level(logging.INFO):
        response = await async_client.post(
            BASE + "/job/run", params={"user_id": "u_owner", "runtime_stage": stage}, headers=headers(),
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    runs = [data] if stage == "draft" else [row["run"] for row in data["results"]]
    assert len(runs) == (1 if stage == "draft" else 2)
    assert all(run["status"] == "failed" and run["reason"] == expected for run in runs)
    assert len(transport.calls) == len(runs)
    assert "openapi.routines.success" in caplog.text
    assert expected in caplog.text
    if reason != expected:
        assert reason not in response.text
        assert reason not in caplog.text
