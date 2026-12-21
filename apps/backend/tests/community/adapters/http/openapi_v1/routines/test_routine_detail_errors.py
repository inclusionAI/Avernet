"""Public routine detail distinguishes a missing job from runtime failure."""

import pytest
from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.openapi_v1.routines.router import get_routine
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
)


class FailingCronDetail:
    def __init__(self, failure):
        self.failure = failure

    async def get_cron_detail(self, **kwargs):
        raise self.failure


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (DeviceAdapterEndpointNotFoundError('{"detail":"Task not found"}'), 404),
        # The engine's delete-missing marker (engine/adapter cron router
        # delete_task) also certifies the job is gone, so a GET that ever sees
        # it classifies the same confirmed absence.
        (
            DeviceAdapterEndpointNotFoundError(
                '{"detail":"Task not found or delete failed"}'
            ),
            404,
        ),
        (DeviceAdapterEndpointNotFoundError('{"detail":"Not Found"}'), 502),
        (DeviceAdapterEndpointNotFoundError("Non-JSON upstream response"), 502),
        (DeviceAdapterHTTPStatusError(503, "Unavailable"), 502),
        (OSError("connection lost"), 502),
    ],
)
async def test_routine_detail_maps_runtime_failure(failure, status):
    request = Request({"type": "http", "method": "GET", "path": "/routines/t1", "headers": []})
    try:
        response = await get_routine(
            routine_id="t1",
            user_id="owner",
            owner_id="owner",
            bot_id="bot",
            request=request,
            factory=FailingCronDetail(failure),
        )
    except HTTPException as exc:
        assert exc.status_code == status
        assert exc.detail == "Routine not found"
    else:
        assert response.status_code == status
