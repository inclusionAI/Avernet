"""Trigger outcomes survive public projection without exposing provider text."""

import logging

import pytest
from starlette.requests import Request

from agentclaw.community.adapters.http.openapi_v1.routines.converter import map_trigger, map_operation_batch
from agentclaw.community.adapters.http.openapi_v1.routines.relay import call_cron
from agentclaw.community.adapters.http.openapi_v1.routines.router import run_routine


@pytest.mark.parametrize("reason", ["already-running", "not-due", "invalid-spec", "cron_api_timeout"])
@pytest.mark.asyncio
async def test_trigger_reason_survives_handler_and_diagnostics(reason, caplog):
    class Service:
        async def run_cron(self, **kwargs):
            assert kwargs["force"] is True
            return {"success": True, "data": {"ran": False, "reason": reason}}

    request = Request({"type": "http", "method": "POST", "path": "/routines/job/run", "headers": []})
    with caplog.at_level(logging.INFO):
        result = await run_routine(
            routine_id="job", user_id="actor", owner_id="owner", bot_id="bot",
            request=request, factory=Service(), runtime_stage="draft",
            device_uuid=None, operator_id=None, actor=None,
        )
    assert result.data.status == "failed"
    assert result.data.reason == reason
    assert reason in caplog.text
    assert "openapi.routines.request" in caplog.text
    assert "openapi.routines.success" in caplog.text


@pytest.mark.parametrize("data", [{"ran": True}, {"ran": False}, {}, {"status": "dispatched", "reason": "already-running"}])
def test_trigger_without_decline_has_no_reason(data):
    assert map_trigger(data, "job").reason is None


@pytest.mark.asyncio
async def test_unknown_reason_is_safe_in_log_and_response(caplog):
    private_reason = "provider detail Authorization=private"

    async def operation():
        return {"success": True, "data": {"ran": False, "reason": private_reason}}

    request = Request({"type": "http", "method": "POST", "path": "/run", "headers": []})
    with caplog.at_level(logging.INFO):
        raw = await call_cron(operation, request=request, actor=None)
    assert raw["data"]["reason"] == private_reason
    mapped = map_trigger(raw["data"], "job")
    assert mapped.status == "failed"
    assert mapped.reason == "cron_api_failed"
    assert private_reason not in mapped.model_dump_json()
    assert private_reason not in caplog.text
    assert "cron_api_failed" in caplog.text


def test_batch_trigger_preserves_each_instance_reason():
    batch = map_operation_batch({"success": True, "data": {
        "results": [
            {"device_uuid": "busy", "success": True, "data": {"ran": False, "reason": "already-running"}},
            {"device_uuid": "started", "success": True, "data": {"ran": True}},
        ], "succeeded": 2, "failed": 0,
    }}, "job", run=True)
    assert batch.results[0].run.status == "failed"
    assert batch.results[0].run.reason == "already-running"
    assert batch.results[1].run.status == "completed"
    assert batch.results[1].run.reason is None
