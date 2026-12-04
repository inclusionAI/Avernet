"""Private execution-agent transport; no route to this prefix in Gateway."""

import hashlib
import hmac
import json
import re
from typing import Annotated

from agentclaw.community.api.evolution_run_service import RunConflict, key
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.di import Injected
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env
from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool as thread

from .bot_access import resolve_bot_permission
from .evolution import ConfigDep
from .evolution_offline import RunProvider

router = APIRouter(prefix="/api/internal/evolution-worker/v1", include_in_schema=False)
Bots = Annotated[BotRepository, Injected(BotRepository)]


def authorize(request, config):
    if not config.worker_token_sha256 or config.smoke_env != get_current_env():
        raise HTTPException(404)
    tokens = request.headers.getlist("authorization")
    if (
        len(tokens) != 1
        or not tokens[0].startswith("Bearer ")
        or not hmac.compare_digest(
            hashlib.sha256(tokens[0][7:].encode()).hexdigest(),
            config.worker_token_sha256,
        )
    ):
        raise HTTPException(401)
    return key(
        config.smoke_env,
        config.builtin_data_tenant,
        config.smoke_entity,
        config.smoke_bot,
    )


async def check(request, config, bots, row, write=False):
    p = row["payload"]
    target = p["bot"]
    if (
        p["strategy"]["image"],
        p["evaluator"]["image"],
        p.get("model", ""),
    ) != config.approved_profiles().get(p["profile"]):
        raise HTTPException(403)
    b = await thread(
        BotAddressResolver(bots).resolve,
        bot_id=config.smoke_bot,
        entity_id=config.smoke_entity,
    )
    if (b.entity_id, b.bot_id, b.current_owner_id) != (
        target["entity_id"],
        target["bot_id"],
        target["owner_id"],
    ):
        raise HTTPException(403)
    level = await resolve_bot_permission(
        request,
        bot_id=b.bot_id,
        caller_id=p["operator"],
        owner_id=b.entity_id,
        explicit=write,
        resolved_bot=b,
    )
    if level < (PermissionLevel.ADMIN if write else PermissionLevel.MEMBER):
        raise HTTPException(403)
    if write:
        assert_bot_mutable(b.bot)


@router.post("/claim")
async def claim(request: Request, config: ConfigDep, provider: RunProvider, bots: Bots):
    scope = authorize(request, config)
    service = provider.get()
    with avernet_tenant_scope(config.builtin_data_tenant):
        row = await thread(service.journal_port().claim, scope)
        if row is None:
            return Response(status_code=204)
        try:
            await check(request, config, bots, row)
            return await thread(service.assignment, row)
        except Exception:
            try:
                await thread(
                    service.journal_port().move,
                    row,
                    "failed",
                    row["payload"] | {"reason": "assignment_refused"},
                )
            except RunConflict:
                pass
            raise HTTPException(409, "Assignment refused") from None


@router.post("/runs/{run}/{attempt}/finish")
async def finish(
    run: str,
    attempt: str,
    request: Request,
    config: ConfigDep,
    provider: RunProvider,
    bots: Bots,
):
    scope = authorize(request, config)
    service = provider.get()
    with avernet_tenant_scope(config.builtin_data_tenant):
        row = await thread(service.journal_port().get, scope, run)
        if row is None or row["state"] != "running" or row["fence"] != attempt:
            raise HTTPException(409)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 65536:
                raise HTTPException(413)
            raw.extend(chunk)
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
            if body == {"error": "execution_unconfirmed"}:
                await thread(
                    service.journal_port().move,
                    row,
                    "failed",
                    row["payload"] | {"reason": "execution_unconfirmed"},
                )
            else:
                if (
                    set(body) != {"sandbox", "result"}
                    or not isinstance(body["result"], dict)
                    or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", body["sandbox"])
                ):
                    raise ValueError
                await check(
                    request,
                    config,
                    bots,
                    row,
                    write=row["payload"]["stage"] == "strategy",
                )
                await service.finish(row, body["result"], body["sandbox"])
        except RunConflict:
            raise HTTPException(409) from None
        except Exception:
            # The strategy commit may already have been reserved; never reopen or repeat it.
            try:
                await thread(
                    service.journal_port().move,
                    row,
                    "failed",
                    row["payload"] | {"reason": "result_refused"},
                )
            except RunConflict:
                pass
            raise HTTPException(422, "Result refused") from None
        return Response(status_code=204)
