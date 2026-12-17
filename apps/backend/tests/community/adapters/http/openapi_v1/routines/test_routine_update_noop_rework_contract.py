"""Rework-loop contract: the idempotent no-op update result keeps PATCH truthful.

The auto-review regression this file pins: an update with nothing to change
is rejected adapter-side with 400 ``No fields to update``; the service
degrades that into a success result, and what the result carries decides
the public answer. The production no-op helper
(``CronRuntimeOperationsMixin._no_fields_to_update_result``) must read the
task back so its ``data`` is the current record — then PATCH
``/bots/{bot_id}/routines/{routine_id}`` answers 200 with the routine,
not 404 "Routine not found" for a routine that exists. When the read-back
fails with a 404 shape (e.g. the task was deleted concurrently), ``data``
stays None and the handler's missing-data collapse keeps expressing "not
found"; any other read-back failure (timeout, adapter 5xx) propagates so
the public surface keeps its real failure semantics instead of collapsing
to a lying 404.

The factory below pipes the REAL helper output into the REAL handler, so a
drift in either the no-op result shape or the handler mapping fails here.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from agentclaw.community.adapters.http.openapi_v1.contracts import (
    CODE_OK,
    Envelope,
)
from agentclaw.community.adapters.http.openapi_v1.routines.router import (
    update_routine,
)
from agentclaw.community.adapters.http.openapi_v1.routines.schemas import (
    Routine,
    RoutineUpdate,
)
from agentclaw.community.core.cron.services import cron_runtime_operations
from agentclaw.community.core.cron.services.cron_runtime_operations import (
    CronRuntimeOperationsMixin,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
)


def _request_without_trace() -> Request:
    return Request({"type": "http", "method": "PATCH", "path": "/", "headers": []})


def _adapter_dict(**overrides):
    base = {
        "id": "t1",
        "bot_id": "bot-x",
        "name": "cron1",
        "enabled": True,
        "schedule": {"kind": "cron", "expr": "0 9 * * *", "tz": "Asia/Shanghai"},
        "payload": {"kind": "message", "message": "echo hi"},
        "created_at_ms": 1722165600000,
        "updated_at_ms": 1722165600000,
    }
    base.update(overrides)
    return base


class _ReadBackCronService(CronRuntimeOperationsMixin):
    """The slice of the relay the production no-op helper needs: a task
    read-back. Records the exact read-back parameters it was asked for."""

    def __init__(self, record=None, read_back_error=None):
        self._record = record
        self._read_back_error = read_back_error
        self.read_back_calls: list[dict] = []

    async def get_cron_detail(self, **kwargs):
        self.read_back_calls.append(dict(kwargs))
        if self._read_back_error is not None:
            raise self._read_back_error
        return {"success": True, "data": dict(self._record)}


class _NoopCronRelayProtocol:
    """update_cron seam for the handler: emit EXACTLY what the production
    no-op helper returns for this read-back service."""

    def __init__(self, read_back: _ReadBackCronService):
        self._read_back = read_back
        self.last_call_kwargs: dict = {}

    async def update_cron(
        self, *, bot_id, user_id, nick_name, task_id, body, runtime_stage="draft", **target
    ):
        self.last_call_kwargs = {
            "bot_id": bot_id,
            "task_id": task_id,
            "body": body,
            "runtime_stage": runtime_stage,
        }
        return await self._read_back._no_fields_to_update_result(
            bot_id=bot_id,
            user_id=user_id,
            nick_name=nick_name,
            task_id=task_id,
            runtime_stage=runtime_stage,
            device_uuid=target.get("device_uuid"),
            operator_id=target.get("operator_id"),
            authenticated_user_id=target.get("authenticated_user_id"),
        )


async def _patch(service, body: RoutineUpdate):
    return await update_routine(
        routine_id="t1",
        body=body,
        user_id="u1",
        owner_id="u1",
        bot_id="bot-x",
        factory=service,
        request=_request_without_trace(),
    )


@pytest.mark.asyncio
async def test_noop_result_with_current_record_answers_200_routine():
    """The production helper's re-filled data must survive the handler as a
    mapped Routine: signature ``success=True data=None message="No fields to
    update"`` collapsing to 404 was the regression."""
    record = _adapter_dict()
    read_back = _ReadBackCronService(record=record)
    service = _NoopCronRelayProtocol(read_back)

    env = await _patch(service, RoutineUpdate())  # nothing set: no-op

    assert isinstance(env, Envelope)
    assert env.code == CODE_OK
    assert isinstance(env.data, Routine)
    assert env.data.routine_id == "t1"
    assert env.data.name == "cron1"
    assert service.last_call_kwargs["body"] == {}
    # the helper really read the task back through the targeting it was given
    assert len(read_back.read_back_calls) == 1
    assert read_back.read_back_calls[0]["task_id"] == "t1"


@pytest.mark.asyncio
async def test_ignored_field_only_update_is_also_a_noop_routine():
    """The review's P1 trigger: {"model": ""} is schema-legal but carries no
    updatable field; the answer is the routine, not a 404."""
    read_back = _ReadBackCronService(record=_adapter_dict())
    service = _NoopCronRelayProtocol(read_back)

    env = await _patch(service, RoutineUpdate(model=""))

    assert isinstance(env, Envelope)
    assert env.code == CODE_OK
    assert isinstance(env.data, Routine)
    assert env.data.routine_id == "t1"
    assert service.last_call_kwargs["body"] == {}


@pytest.mark.asyncio
async def test_noop_read_back_failure_still_answers_404_not_found():
    """A read-back that fails (concurrent delete → adapter 404 on the GET)
    leaves data=None and the handler keeps its missing-data 404 semantics:
    "not found" is the truthful answer for a routine that no longer exists."""
    read_back = _ReadBackCronService(
        read_back_error=DeviceAdapterHTTPStatusError(404, '{"detail":"cron not found"}')
    )
    service = _NoopCronRelayProtocol(read_back)

    with pytest.raises(HTTPException) as exc:
        await _patch(service, RoutineUpdate())
    assert exc.value.status_code == 404
    # the no-op helper swallowed the read-back failure — the contract the
    # failure path relies on is the module's own degradation predicate.
    assert cron_runtime_operations._is_no_fields_to_update_error(
        DeviceAdapterHTTPStatusError(400, '{"detail":"No fields to update"}')
    )
    assert not cron_runtime_operations._is_no_fields_to_update_error(
        DeviceAdapterHTTPStatusError(404, '{"detail":"cron not found"}')
    )


@pytest.mark.asyncio
async def test_noop_read_back_endpoint_not_found_still_answers_404_not_found():
    """The transport's canonical 404 shape (``DeviceAdapterEndpointNotFoundError``)
    is the same "confirmed gone" proof: data stays None and PATCH answers 404."""
    read_back = _ReadBackCronService(
        read_back_error=DeviceAdapterEndpointNotFoundError('{"detail":"Task not found"}')
    )
    service = _NoopCronRelayProtocol(read_back)

    with pytest.raises(HTTPException) as exc:
        await _patch(service, RoutineUpdate())
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_noop_read_back_transient_5xx_is_not_downgraded_to_success(caplog):
    """Patrol P3: a routine that exists but whose read-back fails transiently
    (adapter 5xx) must NOT be answered as an idempotent no-op success — that
    collapsed to a lying 404 "Routine not found". The real adapter error is
    mapped by the public PATCH surface to its 502 envelope semantics (the
    public-error trace at ERROR level is by design: a real failure must stay
    observable)."""
    import json

    from starlette.responses import JSONResponse

    boom = DeviceAdapterHTTPStatusError(502, '{"detail":"adapter boom"}')
    read_back = _ReadBackCronService(read_back_error=boom)
    service = _NoopCronRelayProtocol(read_back)

    response = await _patch(service, RoutineUpdate())

    assert isinstance(response, JSONResponse)
    assert response.status_code == 502
    body = json.loads(response.body)
    assert "not found" not in str(body).lower()


@pytest.mark.asyncio
async def test_noop_read_back_timeout_maps_to_504_instead_of_404():
    """A read-back timeout cannot prove the routine gone either: the public
    PATCH surface keeps its timeout semantics (504 envelope), never a 404."""
    import json

    from starlette.responses import JSONResponse

    from agentclaw.community.core.cron.errors import CronApiTimeoutError

    read_back = _ReadBackCronService(
        read_back_error=CronApiTimeoutError("/api/cron/t1", 3.0)
    )
    service = _NoopCronRelayProtocol(read_back)

    response = await _patch(service, RoutineUpdate())

    assert isinstance(response, JSONResponse)
    assert response.status_code == 504
    body = json.loads(response.body)
    assert "not found" not in str(body).lower()
