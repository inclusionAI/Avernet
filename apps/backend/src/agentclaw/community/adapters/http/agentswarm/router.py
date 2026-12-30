"""agentswarm HTTP adapter — thin FastAPI router + DTO conversion.

Authentication (D25): every public route resolves an authenticated
end-user through ``PrincipalDep`` — an anonymous caller is refused
401 before any route logic (the read/stream/report routes enforce it
explicitly; unauthenticated reads were the regression this contract
now pins, since the explicit-tenant swap removed the transitive
principal dependency that used to carry the guard). ``/health`` and
``/ready`` stay auth-free (liveness probes).

Tenant scope: an explicit, per-request API parameter (``SubmitRunDTO.tenant``
on submit, ``TenantQuery`` everywhere else) — the authenticated caller
names the tenant the run belongs to. It stays a parameter rather than
being read off the principal because the shipped community auth plugin
(BCS) populates no tenant at all: an identity set carrying only a user
falls back to ``DEFAULT_AVERNET_TENANT`` silently, so reading
``principal.tenant`` would quietly scope every request to the default
tenant instead of refusing. The parameter is therefore the single
source of tenancy here. A blank tenant is 422-closed at
validation; no fallback resolves one. Cross-tenant access is refused
at the data layer (repo scoping), so it is indistinguishable from an
unknown run: the same 404 both ways, no "forbidden" oracle.

Auditing (``ac_agent_swarm_audit``, append-only, best-effort): accepted
and rejected submits with admission reasons (``tenant_limit`` /
``global_limit`` / ``queue_depth`` / ``config_missing``), and cancel
outcomes. Route handlers run after the audit seam, so audit failures
can never change a response — :func:`_audit` swallows, and the writer
swallows again.

Versioning (12.8): this surface is ``/openapi/v1/agentswarm`` — additive-only
compatibility within ``v1``; agent/field renames or removals require a new
URL prefix (``/openapi/v2/agentswarm``) — see the version policy in the module
README. ``API_VERSION`` below is the machine-read keyword: it surfaces in
the health payload so operators can pin a fleet against drift.
"""
from __future__ import annotations

import asyncio
import dataclasses
import html
import json
from agentclaw.community.log import get_logger
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from agentclaw.community.api.agentswarm_service import (
    AgentSwarmServiceProtocol, SubmitRunRequest,
)
from agentclaw.community.core.agentswarm.domain.models import (
    AgentKind, AgentSpec, ProviderKind, RunId, RunStatus,
    TenantId,
)
from agentclaw.community.core.agentswarm.domain.models import RunOptions
from agentclaw.community.core.agentswarm.catalog_rule import find_catalog_entry
from agentclaw.community.core.agentswarm.domain.models import AgentDefinitionId
from agentclaw.community.core.agentswarm.service.protocols import (
    AgentAuthorizationState, AgentDefinitionRef, AgentReferenceUnresolved,
    DefinitionManifestInvalid, DefinitionNameConflict, DefinitionRowConflict,
    AgentSwarmConfigError, AgentSwarmRunNotFoundError,
    GlobalRunLimitExceeded, IdentitySourceInvalid, IdentitySourceRequired,
    QueueDepthExceeded, TenantRunLimitExceeded, UserRunLimitExceeded,
    IDENTITY_SOURCE_NO_PASSPORT, IDENTITY_SOURCE_NOT_OWNED,
    IDENTITY_SOURCE_UNVERIFIED,
)
from agentclaw.community.core.agentswarm.repository.audit.impl import AgentSwarmAuditWriter, AuditAction
from agentclaw.community.core.bot_copy.export import (
    BotExportObservations,
    BotManifestExporter,
    BotNotExportable,
)
from agentclaw.community.core.bot_management.render_screen_service_protocol import (
    RenderScreenServiceProtocol,
)
from agentclaw.community.core.bot_startup_script.bot_startup_script_service_protocol import (
    BotStartupScriptServiceProtocol,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.bot.collaborator import (
    CollaboratorRepositoryProtocol,
)
from agentclaw.community.core.skill_center.direct_activation_service_protocol import (
    DirectActivationServiceProtocol,
)
from agentclaw.community.core.skill_center.skill_set_management_service_protocol import (
    SkillSetManagementServiceProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.di import Injected
from agentclaw.community.adapters.http.agentswarm.bot_refs import resolve_bot_refs
from agentclaw.community.adapters.http.agentswarm.expert_refs import resolve_expert_refs
from agentclaw.community.adapters.http.agentswarm.run_projections import (
    _GOAL_EXCERPT_CHARS, _goal_excerpt, _render_report, _to_detail_dto, _to_summary,
)
from agentclaw.community.adapters.http.agentswarm.schemas import (
    AgentCatalogSpecDTO, AgentDetailDTO, AgentMessageDetailDTO,
    AgentResultDetailDTO, AgentAttemptDetailDTO, BotAuthorizationDTO,
    CancelResponseDTO, GuardEventDetailDTO, RoundDetailDTO, RunDetailDTO,
    RunListDTO, RunSummaryDTO, StreamEventDTO, SubmitRunDTO,
    SubmitRunResponseDTO,
    BotRefDTO,
    CreateDefinitionDTO, DefinitionDTO, DefinitionIdDTO, DefinitionListDTO,
    DefinitionVersionsDTO, DefinitionVersionDTO, QueryDefinitionsDTO,
    UpdateDefinitionDTO,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)

logger = get_logger("agentswarm")

API_VERSION = "v1"

AgentSwarmServiceDep = Annotated[
    AgentSwarmServiceProtocol,
    Injected(AgentSwarmServiceProtocol),
]
AgentSwarmAuditWriterDep = Annotated[
    AgentSwarmAuditWriter,
    Injected(AgentSwarmAuditWriter),
]
PrincipalDep = Annotated[Principal, Depends(require_principal)]

router = APIRouter(prefix="/openapi/v1/agentswarm", tags=["agentswarm"])

# The tenant scope is an explicit, per-request API parameter on this
# surface: the authenticated caller names the tenant the run belongs to,
# fail-closed 400 when absent. It is not read off the principal because the
# shipped community auth plugin (BCS) supplies no tenant: a user-only
# identity set makes ``VerifiedCaller.tenant`` fall back to
# ``DEFAULT_AVERNET_TENANT`` silently, so reading it would scope every
# request to the default tenant rather than refuse. The parameter stays the
# single source of tenancy here; cross-tenant access is refused at the data
# layer (repo scoping, D25 unchanged).
TenantQuery = Annotated[
    str,
    Query(min_length=1, max_length=64, description="tenant scope for the run"),
]


def _bot_name_resolver(request: Request, owner_id: str):
    """A callable returning a source Bot's display name, or ``None``.

    Read off the injector rather than declared as a handler parameter, for the
    reason ``bot_refs._service`` records: the read is needed by one route, and
    declaring it would make every harness bind a repository it never uses. A
    deployment without the binding simply reports ids — the detail still
    renders.
    """
    from agentclaw.community.core.repository.protocols.bot import BotRepository

    injector = getattr(request.app.state, "injector", None)
    if injector is None:
        return lambda bot_id, bot_owner: None
    try:
        repo = injector.get(BotRepository)
    except Exception:  # noqa: BLE001 — any resolution failure is "not wired"
        return lambda bot_id, bot_owner: None

    def resolve(bot_id: str, bot_owner: str | None) -> str | None:
        # The provenance row pairs the id with its owner because a bot_id is not
        # globally unique; reading by id alone could return another account's
        # Bot and put the wrong name on this run.
        try:
            row = repo.get_by_id_and_owner(bot_id, bot_owner or owner_id)
        except Exception:  # noqa: BLE001 — a name is best-effort, never fatal
            return None
        name = str((row or {}).get("bot_name") or "").strip()
        return name or None

    return resolve


def _definition_name_resolver(svc, tenant: str, owner_id: str):
    """A callable returning a stored definition's name, or ``None``.

    Scoped to the caller exactly as roster resolution is, so a foreign id cannot
    leak a name. A definition that was deleted after the run resolves to
    ``None`` and the entry keeps reporting its id.
    """

    def resolve(definition_id) -> str | None:
        try:
            definition = svc.get_definition(definition_id, tenant, owner_id)
        except Exception:  # noqa: BLE001 — a name is best-effort, never fatal
            return None
        if definition is None:
            return None
        return definition.name or None

    return resolve


def _is_owned(run, owner_id: str) -> bool:
    """Whether ``run`` belongs to ``owner_id``, or predates ownership records."""
    if run is None:
        return False
    run_owner = (getattr(run, "owner_id", "") or "").strip()
    return not run_owner or run_owner == owner_id


def _owned_or_404(run, owner_id: str) -> None:
    """Refuse a run the caller does not own, exactly as if it did not exist.

    Same 404 as an unknown run on purpose: a distinct "forbidden" would tell a
    caller that a run id exists in their tenant, which is precisely what
    ownership scoping is meant to withhold. Runs predating ``owner_id`` carry an
    empty value and stay readable rather than disappearing.
    """
    if not _is_owned(run, owner_id):
        raise HTTPException(status_code=404, detail="run not found")


def _audit(
    writer: AgentSwarmAuditWriter,
    *,
    tenant: str,
    actor: str,
    action: AuditAction,
    reason: str | None = None,
    run_id: str | None = None,
) -> None:
    """Best-effort boundary audit — layered after the writer's own guard.

    One failure is swallowed inside the writer (DB down, constraint);
    a second here catches a writer that is raises-broken by construction,
    so an audit bug can never 5xx or 4xx the caller's request.
    """
    try:
        writer.record(
            tenant=tenant, actor=actor, action=action,
            reason=reason, run_id=run_id,
        )
    except Exception:
        logger.exception(
            "[AgentSwarmAudit] audit call dropped (action=%s run_id=%s tenant=%s)",
            action, run_id, tenant,
        )


# Bot lifecycle states that matter to the SSE gate stream: the park state
# plus the authorization outcomes that resolve it. Everything else is
# ordinary provisioning drift and must NOT emit a gate event (fast path).
_GATE_STATE = "AWAITING_AUTHORIZATION"


def authorization_gate_deltas(
    last: dict[str, str],
    snapshot: tuple[AgentAuthorizationState, ...],
) -> list[dict]:
    """Per-stream authorization gate crossings for one SSE poll.

    ``last`` is this connection's previous bot state per agent (absent =
    not yet seen by this stream). A delta is emitted when an agent enters
    the human gate from any other state (including "not seen" — a stream
    that attaches mid-park surfaces the pending consent once, URLs
    included) or when its state changes out of the gate (issued resumes
    provisioning; rejected/expired report the terminal auth state).
    Unchanged polls — and every non-gate transition such as the
    auto-issued PROVISIONING→READY path — emit nothing. Emissions ride the
    existing ``agent`` event kind with the same payload shape plus the bot
    fields (``bot_id``, ``bot_state``, and ``authorization`` while parked),
    so no new event vocabulary enters the wire contract.
    """
    deltas: list[dict] = []
    for item in snapshot:
        prev = last.get(item.agent_id)
        entered = (
            item.bot_state == _GATE_STATE and prev != _GATE_STATE
        )
        exited = prev == _GATE_STATE and item.bot_state != _GATE_STATE
        if not (entered or exited):
            continue
        payload: dict = {
            "agent_id": item.agent_id,
            "name": item.name,
            "status": item.status,
            "kind": item.kind,
            "spawn_round": item.spawn_round,
            "bot_id": item.bot_id,
            "bot_state": item.bot_state,
        }
        if item.authorization is not None:
            payload["authorization"] = {
                "state": item.authorization.state,
                "iframe_url": item.authorization.iframe_url,
                "redirect_url": item.authorization.redirect_url,
                "deadline": item.authorization.deadline,
                "application_id": item.authorization.application_id,
            }
        deltas.append(payload)
    return deltas


@router.post("/runs")
async def submit_run(
    dto: SubmitRunDTO,
    svc: AgentSwarmServiceDep,
    principal: PrincipalDep,
    audit_writer: AgentSwarmAuditWriterDep,
    request: Request,
    wait: bool = Query(False, description="block until terminal and return the full run"),
) -> SubmitRunResponseDTO | RunSummaryDTO:
    tenant = (dto.tenant or "").strip()
    # Every reference form is a roster *source*, so any combination of them may
    # appear in one request — a Bot-sourced executor beside an expert-sourced
    # reviewer is the ordinary case. Exporting happens here rather than in the
    # service because export needs platform services the swarm core may not
    # import (D17/D35). A refusal raises before the service is called, so a bad
    # reference never creates a run.
    #
    # `agent_refs` is the exception: resolving it needs the definition
    # repository the service owns, so it stays on the request and the service
    # merges it with `agents` below. Inline `agents` cannot appear beside a
    # reference form (the schema refuses `agents` + `agent_refs`, and presence of
    # either reference array means `agents` was empty), so `exported` is the
    # whole adapter-side roster.
    exported = []
    provenance = []
    if dto.bot_refs:
        bot_specs, bot_provenance = await resolve_bot_refs(
            dto.bot_refs,
            owner_id=principal.user_id,
            request=request,
            tenant=tenant,
        )
        exported.extend(bot_specs)
        provenance.extend(bot_provenance)
    if dto.expert_refs:
        # Exported into an ordinary inline spec — the same shape the Bot branch
        # produces, with a self-contained document instead of a reference one.
        # No provenance is carried: an expert is not addressed by (bot_id,
        # owner_id), and the exported document already rides the run's catalog
        # snapshot.
        exported.extend(
            resolve_expert_refs(
                dto.expert_refs,
                request=request,
                tenant=tenant,
            )
        )
    if exported or dto.bot_refs or dto.expert_refs:
        dto = dto.model_copy(update={"agents": [], "bot_refs": [], "expert_refs": []})
        req = _to_domain(dto, principal.user_id)
        req = dataclasses.replace(
            req,
            agents=tuple(exported),
            bot_ref_provenance=tuple(provenance),
        )
    else:
        req = _to_domain(dto, principal.user_id)
    try:
        if wait:
            run = await svc.submit_sync(req)
            summary: SubmitRunResponseDTO | RunSummaryDTO = _to_summary(run)
            run_id = run.run_id
        else:
            run_id = await svc.submit_async(req)
            summary = SubmitRunResponseDTO(run_id=run_id)
    except TenantRunLimitExceeded:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED, reason="tenant_limit")
        raise
    except UserRunLimitExceeded:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED, reason="user_limit")
        raise
    except GlobalRunLimitExceeded:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED, reason="global_limit")
        raise
    except QueueDepthExceeded:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED, reason="queue_depth")
        raise
    except AgentSwarmConfigError:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED, reason="config_missing")
        raise
    except IdentitySourceRequired:
        # No approval-gated path exists, so this is a caller error, not a
        # transient condition: 400 and the message names the missing field.
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED, reason="identity_source_missing")
        raise
    except IdentitySourceInvalid as exc:
        # Well-formed request naming a source it may not use: 422, matching
        # what create-with-manifest answers for the same condition. The
        # reason distinguishes a Bot the caller cannot use from a passport
        # that could not be looked up, so an audit reader can tell an outage
        # apart from a caller mistake.
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED,
               reason=f"identity_source_invalid_{exc.reason or 'unknown'}")
        raise
    except AgentReferenceUnresolved as exc:
        # Absent, deleted and another owner's definition all answer alike, so a
        # caller cannot use this path to probe the id space.
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED,
               reason="agent_reference_unresolved")
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        # Roster refusals raised by resolution — a duplicate catalog name, or a
        # name too long to spawn. These are caller errors about the request, not
        # server faults, so they answer 422 with their own explanation instead of
        # surfacing as a 500. Before this, both fell through unhandled.
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.SUBMIT_REJECTED,
               reason="roster_rejected")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(audit_writer, tenant=tenant, actor=principal.user_id,
           action=AuditAction.SUBMIT_ACCEPTED, run_id=run_id)
    return summary


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
    audit_writer: AgentSwarmAuditWriterDep,
) -> CancelResponseDTO:
    # Ownership is checked before the mutation: a run outside the caller's set
    # must not be stoppable even though its id is known. A refused attempt is
    # still audited -- a caller probing ids they cannot see is exactly what the
    # trail exists to record.
    try:
        _owned_or_404(svc.get_run(run_id, tenant), principal.user_id)
    except HTTPException:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.CANCEL_REQUESTED, reason="not_found")
        raise
    status = await svc.cancel(run_id, tenant)
    if status == "not_found":
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.CANCEL_REQUESTED, reason="not_found")
        raise HTTPException(status_code=404, detail="run not found")
    _audit(audit_writer, tenant=tenant, actor=principal.user_id,
           action=AuditAction.CANCEL_REQUESTED, run_id=run_id)
    return CancelResponseDTO(run_id=run_id, status=status)


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
) -> RunSummaryDTO:
    run = svc.get_run(run_id, tenant)
    _owned_or_404(run, principal.user_id)
    return _to_summary(run)


@router.get("/runs")
async def list_runs(
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: RunStatus | None = Query(None),
    sort: str | None = Query(
        None,
        description="Sort column: run_id | status | started_at | ended_at. "
                    "Unknown values fall back to newest-first.",
    ),
    order: str | None = Query(
        None, description="Sort direction: asc | desc (default desc).",
    ),
    keyword: str | None = Query(
        None,
        description="Keyword search over the run id and the goal text.",
    ),
):
    # Scoped to the caller: a tenant is a group, not a person, so a tenant-wide
    # list would show one member another's prompts.
    rp = svc.list_runs(tenant, status, page=page, page_size=page_size,
                       owner_id=principal.user_id,
                       sort=sort, order=order, keyword=keyword)
    return RunListDTO(
        items=[_to_summary(r) for r in rp.items],
        total=rp.total,
        page=rp.page,
        page_size=rp.page_size,
    )


@router.get("/runs/{run_id}/detail")
async def run_detail(
    run_id: str,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
    request: Request,
) -> RunDetailDTO:
    from agentclaw.community.core.agentswarm.service.protocols import RunDetail

    detail: RunDetail | None = svc.get_run_detail(run_id, tenant)
    _owned_or_404(detail, principal.user_id)
    return _to_detail_dto(
        detail,
        resolve_bot_name=_bot_name_resolver(request, principal.user_id),
        resolve_definition_name=_definition_name_resolver(
            svc, tenant, principal.user_id,
        ),
    )


@router.get("/runs/{run_id}/events")
async def stream_run(
    run_id: str,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
) -> StreamingResponse:
    # Ownership rides the same answer as a missing run. This route reports
    # "missing" inside the stream rather than at the status line, so refusing
    # a non-owner with a 404 here would confirm to them that the id exists —
    # the one thing the neighbouring single-run routes take care not to say.
    def _sse(event: str, data: dict) -> str:
        evt = StreamEventDTO(event=event, run_id=run_id, data=data)
        return f"event: {evt.event}\ndata: {evt.model_dump_json()}\n\n"

    async def generate():
        run = svc.get_run(run_id, tenant)
        if not _is_owned(run, principal.user_id):
            yield "event: error\ndata: " + json.dumps({"error": "not found"}) + "\n\n"
            return
        yield _sse("status", {"status": run.status.value})
        after_agent = after_round = after_event = 0
        # Per-stream view of each agent's bot state for the authorization
        # gate deltas: absent means this connection has not seen the agent
        # parked yet, so a stream attaching mid-park surfaces the gate
        # once. Not a row cursor — the durable cursors below stay the
        # only replay mechanism (each event once per stream).
        gate_seen: dict[str, str] = {}
        while True:
            try:
                events = svc.run_events(
                    run_id, tenant, after_agent, after_round, after_event,
                )
            except AgentSwarmRunNotFoundError:
                break
            for agent in events.agents:
                yield _sse("agent", {
                    "agent_id": agent.agent_id,
                    "name": agent.name,
                    "status": agent.status.value,
                    "kind": agent.kind.value,
                    "spawn_round": agent.spawn_round,
                })
                after_agent = agent.row_cursor
            for delta in authorization_gate_deltas(
                    gate_seen, events.agent_authorizations):
                yield _sse("agent", delta)
            for item in events.agent_authorizations:
                gate_seen[item.agent_id] = item.bot_state
            for round_event in events.rounds:
                yield _sse("round", {
                    "round_id": round_event.round_id,
                    "stage_index": round_event.stage_index,
                    "cohort_size": round_event.cohort_size,
                })
                after_round = round_event.row_cursor
            for guard in events.guards:
                yield _sse("guard", {"kind": guard.kind.value})
                after_event = guard.row_cursor
            if events.terminal is not None:
                terminal = StreamEventDTO(
                    event="terminal", run_id=run_id,
                    data={"status": events.terminal.value},
                )
                yield (
                    "event: terminal\nid: terminal\nretry: 5000\n"
                    f"data: {terminal.model_dump_json()}\n\n"
                )
                break
            yield _sse("progress", {"status": events.run_status.value})
            await asyncio.sleep(1.0)

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.get("/runs/{run_id}/report", response_class=HTMLResponse)
async def report(
    run_id: str,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
) -> HTMLResponse:
    run = svc.get_run(run_id, tenant)
    _owned_or_404(run, principal.user_id)
    return HTMLResponse(
        _render_report(run),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": API_VERSION}


@router.get("/ready")
async def ready() -> dict[str, bool]:
    return {"ready": True}


def _identity_source_required_handler(
    request: Request, exc: IdentitySourceRequired
) -> JSONResponse:
    # This surface answers every refusal as ``{"error": ...}``; routing these
    # through HTTPException would answer ``{"detail": ...}`` instead, giving a
    # caller two shapes to parse for the same class of failure.
    return JSONResponse(status_code=400, content={"error": str(exc)})


def _identity_source_invalid_handler(
    request: Request, exc: IdentitySourceInvalid
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"error": _identity_source_message(exc)},
    )


def _identity_source_message(exc: IdentitySourceInvalid) -> str:
    """What the caller should do about this refused source.

    The three cases need different actions, so the text differs: a Bot of
    someone else's, a Bot with no issued passport, or a passport that could
    not be looked up. The unverified case must never claim the Bot has no
    passport -- it says only that the source could not be checked.
    """
    fallback = {
        IDENTITY_SOURCE_NOT_OWNED: (
            f"identity_bot_id {exc.bot_id!r} is not a Bot owned by the caller"
        ),
        IDENTITY_SOURCE_NO_PASSPORT: (
            f"identity_bot_id {exc.bot_id!r} holds no issued passport; issue "
            "a passport for it or name another Bot"
        ),
        IDENTITY_SOURCE_UNVERIFIED: (
            f"identity_bot_id {exc.bot_id!r} could not be verified; retry"
        ),
    }.get(exc.reason, (
        f"identity_bot_id {exc.bot_id!r} is not a usable identity source"
    ))
    if exc.agent_name:
        # Several sources may be in play; name the entry to fix.
        return f"agent {exc.agent_name!r}: {exc.message or fallback}"
    return exc.message or fallback


def register_exception_handlers(app: FastAPI) -> FastAPI:
    app.add_exception_handler(TenantRunLimitExceeded, _tenant_limit_handler)
    app.add_exception_handler(UserRunLimitExceeded, _user_limit_handler)
    app.add_exception_handler(GlobalRunLimitExceeded, _global_limit_handler)
    app.add_exception_handler(QueueDepthExceeded, _queue_depth_handler)
    app.add_exception_handler(AgentSwarmConfigError, _config_error_handler)
    app.add_exception_handler(IdentitySourceRequired, _identity_source_required_handler)
    app.add_exception_handler(IdentitySourceInvalid, _identity_source_invalid_handler)
    return app


def _tenant_limit_handler(request: Request, exc: TenantRunLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "error": "tenant_run_limit_exceeded",
            "tenant": exc.tenant,
            "limit": exc.limit,
        },
    )


def _user_limit_handler(request: Request, exc: UserRunLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "error": "user_run_limit_exceeded",
            "limit": exc.limit,
        },
    )


def _global_limit_handler(request: Request, exc: GlobalRunLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "error": "global_run_limit_exceeded",
            "limit": exc.limit,
        },
    )


def _queue_depth_handler(request: Request, exc: QueueDepthExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "error": "queue_depth_exceeded",
            "limit": exc.limit,
        },
    )


def _config_error_handler(request: Request, exc: AgentSwarmConfigError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"error": str(exc)})


def _to_domain(dto: SubmitRunDTO, owner_id: str = "") -> SubmitRunRequest:
    opts = RunOptions.from_dto(dto.options)
    if dto.model is not None:
        # The run-level ``model`` API parameter is the explicit
        # chat-completion model override; it outranks an options.model_name.
        opts = dataclasses.replace(opts, model_name=dto.model)
    return SubmitRunRequest(
        tenant=(dto.tenant or "").strip(),
        goal=dto.goal,
        agents=tuple(
            AgentSpec(
                name=a.name, role=a.role, instructions=a.instructions,
                kind=a.kind, model=a.model,
                engine=a.engine or "",
                bot_type=a.bot_type or "personal",
                identity_file=a.identity_file or "SOUL.md",
                metadata=a.metadata,
                config_manifest=a.config_manifest,
                # Only a bot-kind agent provisions a Bot, so only it carries
                # the run's identity source; an llm agent never holds a
                # passport and must not look as though it does.
                identity_bot_id=(
                    (dto.identity_bot_id or "").strip()
                    if a.kind is AgentKind.BOT else ""
                ),
            )
            for a in dto.agents
        ),
        # The roster's reference form; resolution (and its refusals) happens in
        # the service, before any run row is written.
        agent_refs=tuple(
            AgentDefinitionRef(
                definition_id=AgentDefinitionId(ref.definition_id),
                alias=ref.alias,
            )
            for ref in dto.agent_refs
        ),
        provider=ProviderKind.coerce(dto.provider),
        idempotency_key=dto.idempotency_key,
        owner_id=owner_id,
        run_options=opts,
        identity_bot_id=dto.identity_bot_id,
    )
"""How much of the goal a list row carries.

Long enough to identify a run at a glance; the full goal is one detail read
away. Chosen rather than computed from the row width, so the API contract does
not change with the frontend's layout.
"""

def _definition_dto(d) -> DefinitionDTO:
    return DefinitionDTO(
        definition_id=str(d.definition_id),
        name=d.name,
        role=d.role,
        instructions=d.instructions,
        kind=d.kind.value,
        model=d.model,
        engine=d.engine or None,
        bot_type=d.bot_type,
        manifest_document=d.manifest_document,
        manifest_digest=d.manifest_digest,
        owner_id=d.owner_id,
        creator_id=d.creator_id,
        modifier_id=d.modifier_id,
        definition_row_id=d.row_id,
        created_at=int(d.created_at),
    )


def _definition_or_404(d, definition_id: str):
    if d is None:
        raise HTTPException(status_code=404, detail="definition not found")
    return d


@router.post("/agent/definitions/add", status_code=201)
async def create_definition(
    body: CreateDefinitionDTO,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
    audit_writer: AgentSwarmAuditWriterDep,
) -> DefinitionDTO:
    try:
        created = svc.create_definition(
            tenant=tenant, owner_id=principal.user_id, name=body.name,
            role=body.role, instructions=body.instructions, kind=body.kind,
            model=body.model, engine=body.engine or "",
            bot_type=body.bot_type or "personal",
            manifest_document=body.manifest_document,
        )
    except DefinitionNameConflict as exc:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.DEFINITION_NAME_CONFLICT)
        raise HTTPException(
            status_code=409,
            detail=f"definition_name_conflict: a definition named "
                   f"{exc.name!r} already exists",
        ) from exc
    except DefinitionManifestInvalid as exc:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.DEFINITION_MANIFEST_REJECTED)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(audit_writer, tenant=tenant, actor=principal.user_id,
           action=AuditAction.DEFINITION_CREATED)
    return _definition_dto(created)


@router.post("/agent/definitions/list")
async def list_definitions(
    body: QueryDefinitionsDTO,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
) -> DefinitionListDTO:
    found = svc.list_definitions(
        tenant, principal.user_id, name_filter=body.name,
        page=body.page, page_size=body.page_size,
    )
    return DefinitionListDTO(
        items=[_definition_dto(d) for d in found.items],
        total=found.total,
        page=found.page,
        page_size=found.page_size,
    )


@router.post("/agent/definitions/get")
async def get_definition(
    body: DefinitionIdDTO,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
) -> DefinitionDTO:
    d = svc.get_definition(
        AgentDefinitionId(body.definition_id), tenant, principal.user_id,
    )
    return _definition_dto(_definition_or_404(d, body.definition_id))


@router.post("/agent/definitions/versions")
async def list_definition_versions(
    body: DefinitionIdDTO,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
) -> DefinitionVersionsDTO:
    versions = svc.list_definition_versions(
        AgentDefinitionId(body.definition_id), tenant, principal.user_id,
    )
    if not versions:
        # No row at all: absent, or another owner's. Reported alike so the id
        # space cannot be probed. A *deleted* definition still has rows, and is
        # reported below with deleted=true rather than as absent.
        raise HTTPException(status_code=404, detail="definition not found")
    # Deleted is stated, not inferred: a retired row and a superseded row look
    # identical, so "no live version" is the only signal and it is easy to miss.
    deleted = not any(v.is_live for v in versions)
    return DefinitionVersionsDTO(
        definition_id=str(body.definition_id),
        deleted=deleted,
        versions=[
            DefinitionVersionDTO(
                definition_row_id=v.row_id,
                is_live=v.is_live,
                manifest_digest=v.manifest_digest,
                creator_id=v.creator_id,
                modifier_id=v.modifier_id,
                created_at=int(v.created_at),
            )
            for v in versions
        ],
    )


@router.post("/agent/definitions/update")
async def update_definition(
    body: UpdateDefinitionDTO,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
    audit_writer: AgentSwarmAuditWriterDep,
) -> DefinitionDTO:
    try:
        updated = svc.update_definition(
            definition_id=AgentDefinitionId(body.definition_id), tenant=tenant,
            owner_id=principal.user_id, expected_row_id=body.definition_row_id,
            name=body.name, role=body.role, instructions=body.instructions,
            kind=body.kind, model=body.model, engine=body.engine or "",
            bot_type=body.bot_type or "personal",
            manifest_document=body.manifest_document,
        )
    except AgentSwarmRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail="definition not found") from exc
    except DefinitionRowConflict as exc:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.DEFINITION_ROW_CONFLICT)
        # Two different refusals share 409, so each says which it is: a name the
        # caller already uses, or a version that moved on under them.
        raise HTTPException(
            status_code=409,
            detail=f"definition_version_conflict: {exc}",
        ) from exc
    except DefinitionNameConflict as exc:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.DEFINITION_NAME_CONFLICT)
        raise HTTPException(
            status_code=409,
            detail=f"definition_name_conflict: a definition named "
                   f"{exc.name!r} already exists",
        ) from exc
    except DefinitionManifestInvalid as exc:
        _audit(audit_writer, tenant=tenant, actor=principal.user_id,
               action=AuditAction.DEFINITION_MANIFEST_REJECTED)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(audit_writer, tenant=tenant, actor=principal.user_id,
           action=AuditAction.DEFINITION_REVISED)
    return _definition_dto(updated)


@router.post("/agent/definitions/delete")
async def delete_definition(
    body: DefinitionIdDTO,
    svc: AgentSwarmServiceDep,
    tenant: TenantQuery,
    principal: PrincipalDep,
    audit_writer: AgentSwarmAuditWriterDep,
) -> dict[str, int]:
    retired = svc.delete_definition(
        AgentDefinitionId(body.definition_id), tenant, principal.user_id,
    )
    if retired == 0:
        raise HTTPException(status_code=404, detail="definition not found")
    _audit(audit_writer, tenant=tenant, actor=principal.user_id,
           action=AuditAction.DEFINITION_DELETED)
    return {"retired": retired}
