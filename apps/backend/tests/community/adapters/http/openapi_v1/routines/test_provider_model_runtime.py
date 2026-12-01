"""Provider-qualified models and runtime survive the public task API boundary."""

import pytest
from starlette.requests import Request

from agentclaw.community.adapters.http.openapi_v1.routines.converter import _map_routine
from agentclaw.community.adapters.http.openapi_v1.routines.router import (
    create_routine,
    update_routine,
)
from agentclaw.community.adapters.http.openapi_v1.routines.schemas import (
    RoutineSpec,
    RoutineUpdate,
    ScheduleTrigger,
)


class RecordingCronService:
    def __init__(self):
        self.body = None

    async def create_cron(self, **kwargs):
        self.body = kwargs["body"]
        return {"success": True, "data": {
            "id": "job", "name": "provider", "schedule": {"expr": "0 9 * * *"},
            "payload": {"message": "run", **self.body},
        }}

    async def update_cron(self, **kwargs):
        return await self.create_cron(**kwargs)


def request():
    return Request({"type": "http", "method": "POST", "path": "/", "headers": []})


@pytest.mark.asyncio
async def test_provider_routine_create_forwards_runtime_with_full_model_id():
    service = RecordingCronService()
    body = RoutineSpec(name="provider", trigger=ScheduleTrigger(cron="0 9 * * *"),
                       command="run", model="codex/provider/alpha/vendor/model", runtime="codex")
    await create_routine(bot_id="bot-x", body=body, user_id="u1", owner_id="u1",
                         factory=service, request=request())
    assert service.body["runtime"] == "codex"
    assert service.body["model"] == body.model


@pytest.mark.asyncio
async def test_provider_routine_update_forwards_runtime_with_full_model_id():
    service = RecordingCronService()
    body = RoutineUpdate(model="codex/provider/alpha/vendor/model", runtime="codex")
    await update_routine(routine_id="t1", bot_id="bot-x", body=body, user_id="u1", owner_id="u1",
                         factory=service, request=request())
    assert service.body == {"model": body.model, "runtime": "codex"}


def test_provider_routine_readback_uses_payload_runtime_not_request_target_stage():
    routine = _map_routine({"payload": {"model": "codex/provider/alpha/vendor/model", "runtime": "codex"},
                            "runtime_stage": "online"})
    assert routine.runtime == "codex"
    assert routine.runtime_stage == "online"
