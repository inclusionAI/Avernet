"""Private, scoped native-task snapshots. No publisher or browser credentials."""

import hashlib
import hmac
from typing import Annotated, Literal

from agentclaw.community.api.evolution_run_service import (
    EvolutionRunServiceProtocol,
    RunConflict,
    key,
)
from agentclaw.community.core.evolution_bindings.clawevolve import PROFILE
from agentclaw.community.di import Injected
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env
from fastapi import APIRouter, HTTPException, Request
from injector import ProviderOf
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

router = APIRouter(prefix="/api/internal/evolution/v1", include_in_schema=False)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    task_id: str = Field(min_length=1, max_length=128)
    version: int = Field(gt=0, le=2**53 - 1)
    status: Literal["running", "completed", "failed", "cancelled"]
    stage: str = Field(pattern=r"^[a-z_]{1,64}$")
    step_id: str | None = Field(default=None, max_length=128)
    bench_decision: Literal["passed", "not_improved", "bench_failed"] | None = None
    effect: Literal["retained", "baseline", "incomplete"] | None = None

    @model_validator(mode="after")
    def validate_evidence(self):
        if self.status == "completed":
            if not self.step_id or not self.bench_decision or not self.effect:
                raise ValueError("missing completion evidence")
        elif self.effect or self.bench_decision:
            raise ValueError("unexpected completion evidence")
        return self


def receive(journal, scope, run_id, event):
    row = journal.get(scope, run_id)
    if not row or row["payload"].get("profile") != PROFILE:
        raise HTTPException(404)
    p = row["payload"]
    previous = p.get("native_task", {})
    if previous and previous["task_id"] != event.task_id:
        raise HTTPException(404)
    snapshot = event.model_dump(exclude_none=True)
    if row["state"] != "running":
        return "ack" if event.status == row["state"] and previous == snapshot else "stop"
    if not previous:
        return "wait"
    if event.version <= previous["version"]:
        if event.version == previous["version"] and previous != snapshot:
            raise HTTPException(409)
        return "continue"
    try:
        journal.move(row, event.status, p | {"native_task": snapshot})
    except RunConflict:
        return "wait"
    return "continue" if event.status == "running" else "ack"


@router.post("/runs/{run_id}/external-events")
async def external_event(
    request: Request,
    run_id: str,
    config: Annotated[EvolutionControlConfig, Injected(EvolutionControlConfig)],
    runs: Annotated[
        ProviderOf[EvolutionRunServiceProtocol],
        Injected(ProviderOf[EvolutionRunServiceProtocol]),
    ],
):
    from starlette.concurrency import run_in_threadpool

    if not config.clawevolve_callback_sha256 or config.smoke_env != get_current_env():
        raise HTTPException(404)
    callback_header = request.headers.get("x-rsi-callback", "")
    if not callback_header or not hmac.compare_digest(
        hashlib.sha256(callback_header.encode()).hexdigest(), config.clawevolve_callback_sha256
    ):
        raise HTTPException(401)
    raw = await request.body()
    if len(raw) > 4096:
        raise HTTPException(413)
    try:
        event = Snapshot.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422) from None
    with avernet_tenant_scope(config.builtin_data_tenant):
        scope = key(
            config.smoke_env,
            config.builtin_data_tenant,
            config.smoke_entity,
            config.smoke_bot,
        )
        action = await run_in_threadpool(
            receive, runs.get().journal_port(), scope, run_id, event
        )
    return {"action": action}
