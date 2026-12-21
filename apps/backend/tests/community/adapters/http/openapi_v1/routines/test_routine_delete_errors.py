"""Public routine delete distinguishes a missing job from runtime failure.

Mirrors ``test_routine_detail_errors.py`` for the DELETE seam: the engine's
versioned missing-task 404 body must surface as a public 404, while every
other upstream failure keeps the fixed "Cron relay service error" mapping.

Engine contract (same repo, engine/adapter/src/engine/community/api/cron/router.py):
- cron.get missing -> 404 ``{"detail": "Task not found"}``
- cron.delete missing/failed -> 404 ``{"detail": "Task not found or delete failed"}``
  (the OpenClaw plugin's ``cron_remove`` returns False for a missing job)
"""

import json

import pytest
from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.openapi_v1.response_envelope import (
    unmapped_error_response,
)
from agentclaw.community.adapters.http.openapi_v1.routines.router import (
    delete_routine,
)
from agentclaw.community.core.cron.errors import (
    CronApiTimeoutError,
    CronRelayError,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
)


class FailingCronDelete:
    def __init__(self, failure):
        self.failure = failure

    async def delete_cron(self, **kwargs):
        raise self.failure


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status"),
    [
        # Engine delete_task returns 404 "Task not found or delete failed" when
        # the job is already absent on the engine.
        (
            DeviceAdapterEndpointNotFoundError(
                '{"detail":"Task not found or delete failed"}'
            ),
            404,
        ),
        # Engine get_task missing marker also confirms the routine is absent.
        (DeviceAdapterEndpointNotFoundError('{"detail":"Task not found"}'), 404),
        # Non-versioned 404s, non-JSON bodies, 5xx, transport errors, and
        # timeouts keep their existing fixed public failure mappings.
        (DeviceAdapterEndpointNotFoundError('{"detail":"Not Found"}'), 502),
        (DeviceAdapterEndpointNotFoundError("Non-JSON upstream response"), 502),
        (DeviceAdapterHTTPStatusError(503, "Unavailable"), 502),
        (OSError("connection lost"), 502),
        (CronApiTimeoutError("/api/cron/routine-missing-1", 30), 504),
    ],
)
async def test_routine_delete_maps_runtime_failure(failure, status):
    request = Request(
        {
            "type": "http",
            "method": "DELETE",
            "path": "/openapi/v1/bots/bot-test-1/routines/routine-missing-1",
            "headers": [],
        }
    )
    with pytest.raises(HTTPException) as exc:
        await delete_routine(
            routine_id="routine-missing-1",
            user_id="user-test-1",
            owner_id="user-test-1",
            bot_id="bot-test-1",
            request=request,
            factory=FailingCronDelete(failure),
        )
    assert exc.value.status_code == status
    assert exc.value.__cause__ is None
    if status == 404:
        # Same public text as the existing success=False branch — no new error
        # surface, and upstream engine bodies never leak.
        assert exc.value.detail == "Routine not found or delete failed"
    else:
        assert exc.value.detail == "Cron relay service error"


@pytest.mark.asyncio
async def test_routine_delete_missing_404_renders_public_not_found_envelope():
    # Verify the public HTTP 404 envelope produced from the handler's
    # HTTPException carries the standard 404000 code, phrase, and trace id
    # without leaking the raw upstream engine body.
    request = Request(
        {
            "type": "http",
            "method": "DELETE",
            "path": "/openapi/v1/bots/bot-test-1/routines/routine-missing-1",
            "headers": [],
        }
    )
    request.state.trace_id = "req-test-1"
    with pytest.raises(HTTPException) as exc:
        await delete_routine(
            routine_id="routine-missing-1",
            user_id="user-test-1",
            owner_id="user-test-1",
            bot_id="bot-test-1",
            request=request,
            factory=FailingCronDelete(
                DeviceAdapterEndpointNotFoundError(
                    '{"detail":"Task not found or delete failed"}'
                )
            ),
        )
    response = unmapped_error_response(
        exc.value.status_code, request, detail=exc.value.detail
    )
    assert response.status_code == 404
    body = json.loads(response.body)
    assert body == {
        "code": 404000,
        "message": "Not Found",
        "data": None,
        "request_id": "req-test-1",
    }


@pytest.mark.asyncio
async def test_routine_delete_published_stage_rejection_is_preserved():
    # A published-stage delete is a business rejection: keep today's
    # error_code -> HTTPException mapping (403 via the handler's
    # CronRelayError branch), independent of the new missing-routine rule.
    request = Request(
        {
            "type": "http",
            "method": "DELETE",
            "path": "/openapi/v1/bots/bot-test-1/routines/routine-missing-1",
            "headers": [],
        }
    )
    with pytest.raises(HTTPException) as exc:
        await delete_routine(
            routine_id="routine-missing-1",
            user_id="user-test-1",
            owner_id="user-test-1",
            bot_id="bot-test-1",
            request=request,
            factory=FailingCronDelete(
                CronRelayError("Published routine cannot be deleted", error_code=403)
            ),
        )
    assert exc.value.status_code == 403
    assert exc.value.detail == "Cron relay service error"


@pytest.mark.asyncio
async def test_routine_delete_engine_envelope_failure_paths_are_preserved():
    # Non-raising envelope failures keep their existing classification:
    # an engine timeout text maps to 502 "Routine delete timed out" and any
    # other failure to 404 "Routine not found or delete failed".
    class EnvelopeCronDelete:
        def __init__(self, error):
            self._error = error

        async def delete_cron(self, **kwargs):
            return {"success": False, "error": self._error}

    request = Request(
        {
            "type": "http",
            "method": "DELETE",
            "path": "/openapi/v1/bots/bot-test-1/routines/routine-missing-1",
            "headers": [],
        }
    )
    with pytest.raises(HTTPException) as timed_out:
        await delete_routine(
            routine_id="routine-missing-1",
            user_id="user-test-1",
            owner_id="user-test-1",
            bot_id="bot-test-1",
            request=request,
            factory=EnvelopeCronDelete("upstream request timeout after 30s"),
        )
    assert timed_out.value.status_code == 502
    assert timed_out.value.detail == "Routine delete timed out"

    with pytest.raises(HTTPException) as failed:
        await delete_routine(
            routine_id="routine-missing-1",
            user_id="user-test-1",
            owner_id="user-test-1",
            bot_id="bot-test-1",
            request=request,
            factory=EnvelopeCronDelete("no such task"),
        )
    assert failed.value.status_code == 404
    assert failed.value.detail == "Routine not found or delete failed"
