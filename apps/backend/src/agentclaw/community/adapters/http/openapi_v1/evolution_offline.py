"""Public presentation of the admitted single-Bot offline RSI lane."""

import re
from datetime import UTC, datetime
from typing import Annotated

from agentclaw.community.api.evolution_run_service import (
    EvolutionRunServiceProtocol,
    RunConflict,
    key,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_management.owner_handoff.contracts import HandoffError
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)
from agentclaw.community.di import Injected
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from avernet_genome.errors import RefNotFound, RevisionNotFound
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from injector import ProviderOf
from starlette.concurrency import run_in_threadpool as thread

from .authorization_rules_evolution import BASE
from .bot_access import resolve_bot_permission
from .bots.genome import bot_ref
from .response_envelopes import accepted, envelope

RunProvider = Annotated[
    ProviderOf[EvolutionRunServiceProtocol],
    Injected(ProviderOf[EvolutionRunServiceProtocol]),
]


def view(row):
    p = row["payload"]
    state = row["state"]
    return dict(
        id=row["id"],
        binding_id=p["binding_id"],
        strategy=p["strategy"]["ref"],
        evaluator=p["evaluator"]["ref"],
        status={"committing": "running", "expired": "failed"}.get(state, state),
        stage=p["stage"],
        parent_revision=p["parent"],
        mutation_scope=p["scope"],
        candidate_count=int("candidate" in p),
        scores=p["scores"],
        verdict=p.get("verdict"),
        end_reason="deadline_exceeded" if state == "expired" else p.get("reason"),
        created_at=datetime.fromtimestamp(row["created"], UTC).isoformat(),
        attempt=1,
        summary=p.get("verdict"),
        budget_used={
            "rollouts": sum(e["details"]["stage"] != "strategy" for e in p["events"])
        },
    )


def refusal(request, status, domain_code):
    data = envelope(
        None, request, code=status * 1000, message="Run not submitted"
    ).model_dump(mode="json")
    return JSONResponse(data | {"error": {"code": domain_code}}, status_code=status)


async def dispatch(request, bot, operator, caller, config, provider):
    env, tenant = get_current_env(), get_current_avernet_tenant()
    if not config.worker_token_sha256 or (env, tenant, bot.entity_id, bot.bot_id) != (
        config.smoke_env,
        config.builtin_data_tenant,
        config.smoke_entity,
        config.smoke_bot,
    ):
        raise HTTPException(503, "Backend evolution execution is not enabled")
    suffix = request.scope["route"].path.removeprefix(BASE)
    if not suffix.startswith("/runs"):
        raise HTTPException(503, "Offline profile does not allow promotion or review")
    service = provider.get()
    scope = key(env, tenant, bot.entity_id, bot.bot_id)
    write = request.method == "POST"
    if write:
        if caller.is_application or not operator:
            raise HTTPException(403, "Built-in human operator required")
        level = await resolve_bot_permission(
            request,
            bot_id=bot.bot_id,
            caller_id=operator,
            owner_id=bot.entity_id,
            explicit=True,
            resolved_bot=bot,
        )
        if level < PermissionLevel.ADMIN:
            raise HTTPException(403, "Explicit Bot administrator required")
        try:
            assert_bot_mutable(bot.bot)
        except HandoffError as exc:
            raise HTTPException(409, str(exc)) from None
    try:
        if suffix == "/runs" and write:
            keys = request.headers.getlist("idempotency-key")
            if not keys:
                raise HTTPException(428, "Idempotency-Key required")
            if len(keys) != 1 or not re.fullmatch(r"[!-~]{1,128}", keys[0]):
                raise HTTPException(400, "Invalid Idempotency-Key")
            if len(await request.body()) > 32768:
                raise HTTPException(413)
            target = bot_ref(
                dict(bot.bot), owner_id=bot.current_owner_id, bot_id=bot.bot_id
            )
            rid = await thread(
                service.submit,
                env,
                tenant,
                target,
                operator,
                keys[0],
                await request.json(),
                config.approved_profiles(),
            )
            return JSONResponse(
                accepted({"run": rid}, request).model_dump(mode="json"), status_code=202
            )
        if suffix == "/runs":
            page = int(request.query_params.get("page", 1))
            size = int(request.query_params.get("page_size", 20))
            total, rows = await thread(service.journal_port().page, scope, page, size)
            data = dict(
                runs=[view(r) for r in rows], total=total, page=page, page_size=size
            )
        else:
            row = await thread(
                service.journal_port().get, scope, request.path_params["run_id"]
            )
            if row is None:
                raise HTTPException(404)
            p = row["payload"]
            if suffix.endswith(":cancel"):
                if row["state"] not in ("running", "queued", "cancelled"):
                    raise RunConflict
                if row["state"] != "cancelled":
                    row = await thread(
                        service.journal_port().move,
                        row,
                        "cancelled",
                        p | {"reason": "operator_cancelled"},
                    )
                data = {"run": view(row)}
            elif suffix.endswith("/evidence"):
                after = int(request.query_params.get("after", 0))
                events = [e for e in p["events"] if e["id"] > after]
                data = dict(
                    events=events,
                    jobs=[
                        dict(
                            job_id=e["details"]["job_id"],
                            attempt=1,
                            worker_id=None,
                            lease_expires_at=None,
                            open=0,
                        )
                        for e in p["events"]
                    ],
                    next_cursor=events[-1]["id"] if events else after,
                )
            elif suffix.endswith("/candidates"):
                data = {"candidates": [p["candidate"]] if "candidate" in p else []}
            elif suffix.endswith("/strategy-output"):
                data = {"output": None}
            else:
                data = {"run": view(row)}
    except RunConflict:
        raise HTTPException(
            409, "Conflicting submission or changed run state"
        ) from None
    except (RefNotFound, RevisionNotFound):
        return refusal(request, 409, "no_genome_baseline")
    except ValueError:
        if suffix == "/runs" and write:
            return refusal(request, 422, "binding_check_failed")
        raise HTTPException(422, "Invalid request") from None
    return JSONResponse(envelope(data, request).model_dump(mode="json"))
