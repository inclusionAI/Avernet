"""Run read-surface projections: summary, detail and the HTML report.

Split from ``router.py`` at the 1000-line module cap. One cohesive adapter
concern: turning a run's durable rows and stream rows into the DTOs and the
HTML the read routes answer with. The routes stay in ``router.py`` and import
these through the leading-underscore names they already used.
"""
from __future__ import annotations

import html

from agentclaw.community.adapters.http.agentswarm.expert_refs import (
    EXPERT_REF_METADATA_KEY,
    EXPERT_REF_NAME_METADATA_KEY,
)
from agentclaw.community.adapters.http.agentswarm.schemas import (
    AgentAttemptDetailDTO, AgentCatalogSpecDTO, AgentDetailDTO,
    AgentMessageDetailDTO, AgentResultDetailDTO, GuardEventDetailDTO,
    BotAuthorizationDTO, FailedAgentDetailDTO, RoundDetailDTO, RunDetailDTO,
    RunSummaryDTO,
)
from agentclaw.community.core.agentswarm.catalog_rule import find_catalog_entry
from agentclaw.community.core.agentswarm.domain.models import RunStatus

def _goal_excerpt(goal: str) -> str:
    """A goal shortened for listing, cut on a word boundary where one is near.

    Whitespace — newlines in particular — collapses to single spaces: a goal is
    free text and a list row must stay one line.
    """
    collapsed = " ".join((goal or "").split())
    if len(collapsed) <= _GOAL_EXCERPT_CHARS:
        return collapsed
    return collapsed[:_GOAL_EXCERPT_CHARS].rstrip() + "…"


_GOAL_EXCERPT_CHARS = 160

def _goal_excerpt(goal: str) -> str:
    """A goal shortened for listing, cut on a word boundary where one is near.

    Whitespace — newlines in particular — collapses to single spaces: a goal is
    free text and a list row must stay one line.
    """
    collapsed = " ".join((goal or "").split())
    if len(collapsed) <= _GOAL_EXCERPT_CHARS:
        return collapsed
    return collapsed[:_GOAL_EXCERPT_CHARS].rstrip() + "…"

def _to_summary(run) -> RunSummaryDTO:
    return RunSummaryDTO(
        run_id=run.run_id,
        row_id=run.row_id,
        status=run.status.value,
        termination_reason=run.termination_reason.value if run.termination_reason else None,
        final_answer=run.final_answer,
        error=run.error,
        started_at=run.started_at,
        ended_at=run.ended_at,
        goal_excerpt=_goal_excerpt(run.goal),
    )


def _source_names(
    detail,
    *,
    resolve_bot_name,
    resolve_definition_name,
) -> dict[str, str]:
    """Display names for the Bot and definition behind each catalog entry.

    The snapshot records *ids*, not names: a Bot reference cites
    ``(bot_id, owner_id)`` and a definition reference cites ``definition_id``,
    both of which stay valid when the source is renamed afterwards. So a name is
    resolved here, at read time, rather than stamped at submit — which has one
    consequence worth stating: a run whose source was renamed reports the
    *current* name, not the one it ran under. That is the trade the read-time
    resolution makes, and it is why the expert case keeps its own snapshot copy
    (``source_expert_name``): an expert has no table to re-read.

    Both resolvers return ``None`` for an unknown or deleted source — a run
    outlives its sources, and a deleted one must still render. The caller falls
    back to the id, which is always on the entry.
    """
    names: dict[str, str] = {}
    for entry in detail.agent_catalog:
        bot = detail.bot_refs.get(entry.name)
        if bot is not None:
            resolved = resolve_bot_name(bot.source_bot_id, bot.source_owner_id)
            if resolved:
                names[entry.name] = resolved
            continue
        ref = detail.agent_refs.get(entry.name)
        if ref is not None:
            resolved = resolve_definition_name(ref.definition_id)
            if resolved:
                names[entry.name] = resolved
    return names


def _to_detail_dto(
    detail,
    *,
    resolve_bot_name=None,
    resolve_definition_name=None,
) -> RunDetailDTO:
    """Project a run onto the detail DTO.

    ``resolve_bot_name`` / ``resolve_definition_name`` are optional so a caller
    with no repositories (tests, the report surface) still gets a complete DTO
    — the entry then simply reports its id, which is what the previous
    behaviour was for every entry.
    """
    from agentclaw.community.adapters.http.agentswarm.schemas import (
        AgentAttemptDetailDTO, AgentMessageDetailDTO,
    )
    names: dict[str, str] = {}
    if resolve_bot_name is not None or resolve_definition_name is not None:
        names = _source_names(
            detail,
            resolve_bot_name=resolve_bot_name or (lambda bot_id, owner_id: None),
            resolve_definition_name=(
                resolve_definition_name or (lambda definition_id: None)
            ),
        )
    return RunDetailDTO(
        run_id=detail.run_id,
        status=detail.status,
        termination_reason=detail.termination_reason,
        final_answer=detail.final_answer,
        error=detail.error,
        started_at=detail.started_at,
        ended_at=detail.ended_at,
        tenant=detail.tenant,
        goal=detail.goal,
        # Inherited from RunSummaryDTO; the detail carries the full goal, so the
        # excerpt here only keeps the field populated for shared consumers.
        goal_excerpt=_goal_excerpt(detail.goal),
        provider=detail.provider,
        agent_catalog=[
            AgentCatalogSpecDTO(
                name=spec.name,
                role=spec.role,
                kind=spec.kind.value,
                model=spec.model,
                engine=spec.engine,
                definition_id=(
                    str(prov.definition_id)
                    if (prov := detail.agent_refs.get(spec.name)) else None
                ),
                definition_row_id=(
                    prov.definition_row_id if prov else None
                ),
                # Read-time resolution beside the id, for the same reason as the
                # Bot name: the snapshot kept the id, and a definition may have
                # been renamed (or superseded) since.
                definition_name=names.get(spec.name) if prov else None,
                source_bot_id=(
                    bot_prov.source_bot_id
                    if (bot_prov := detail.bot_refs.get(spec.name)) else None
                ),
                source_bot_owner_id=(
                    bot_prov.source_owner_id if bot_prov else None
                ),
                # Resolved at read time from the provenance row, never stored:
                # a Bot can be renamed after the run, and the id is what the
                # snapshot kept. Absent when the source has since been deleted,
                # in which case the id above stays the only label.
                source_bot_name=names.get(spec.name) if bot_prov else None,
                # Read off the snapshot rather than a provenance table: an
                # expert has none, and the resolver stamped the id into the
                # entry's own metadata at submit.
                source_expert_id=spec.metadata.get(EXPERT_REF_METADATA_KEY),
                source_expert_name=spec.metadata.get(
                    EXPERT_REF_NAME_METADATA_KEY
                ),
            )
            for spec in detail.agent_catalog
        ],
        agents=[
            AgentDetailDTO(
                agent_id=a.agent_id,
                name=a.name,
                catalog_name=(
                    entry.name
                    if (entry := find_catalog_entry(
                        detail.agent_catalog, a.name)) is not None
                    else None
                ),
                role=a.role,
                objective=getattr(a, "objective", None),
                kind=a.kind,
                status=a.status,
                parent_agent_id=a.parent_agent_id,
                depth=a.depth,
                spawn_round=a.spawn_round,
                idempotency_key=a.idempotency_key,
                attempts=a.attempts,
                bot_id=a.bot_id,
                bot_state=a.bot_state,
                error=a.error,
                output=a.output,
                started_at=a.started_at,
                ended_at=a.ended_at,
                authorization=(
                    BotAuthorizationDTO(
                        state=a.authorization.state,
                        iframe_url=a.authorization.iframe_url,
                        redirect_url=a.authorization.redirect_url,
                        deadline=a.authorization.deadline,
                        application_id=a.authorization.application_id,
                    )
                    if a.authorization is not None else None
                ),
                result=AgentResultDetailDTO(
                    payload=a.result.payload,
                    artifact_key=a.result.artifact_key,
                    routed_at=a.result.routed_at,
                ) if a.result is not None else None,
                attempt_ledger=[
                    AgentAttemptDetailDTO(
                        claim_epoch=t.claim_epoch,
                        slice_retry_index=t.slice_retry_index,
                        executor_kind=t.executor_kind,
                        executor_id=t.executor_id,
                        executor_name=t.executor_name,
                        binding_state=t.binding_state,
                        result_status=t.result_status,
                        result_message=t.result_message,
                        started_at=t.started_at,
                    )
                    for t in a.attempt_ledger
                ],
                messages=[
                    AgentMessageDetailDTO(
                        message_id=m.message_id,
                        agent_id=m.agent_id,
                        seq=m.seq,
                        role=m.role,
                        content=m.content,
                        decision=m.decision,
                        token_usage=m.token_usage,
                        artifact_key=m.artifact_key,
                        created_at=m.created_at,
                    )
                    for m in a.messages
                ],
            )
            for a in detail.agents
        ],
        rounds=[
            RoundDetailDTO(
                round_id=r.round_id,
                stage_index=r.stage_index,
                orchestrator_steps=r.orchestrator_steps,
                slowest_attempt_steps=r.slowest_attempt_steps,
                cohort_agent_ids=list(r.cohort_agent_ids),
                started_at=r.started_at,
                ended_at=r.ended_at,
            )
            for r in detail.rounds
        ],
        guards=[
            GuardEventDetailDTO(
                event_id=g.event_id,
                agent_id=g.agent_id,
                kind=g.kind,
                details=g.details,
                created_at=g.created_at,
            )
            for g in detail.guards
        ],
        failed_agents=[
            FailedAgentDetailDTO(
                agent_id=f.agent_id,
                name=f.name,
                objective=f.objective,
                status=f.status,
                error=f.error,
            )
            for f in getattr(detail, "failed_agents", ())
        ],
    )


def _render_report(run) -> str:
    # P0-5 (stored XSS): interpolate only html-escaped dynamic values —
    # even server-generated-looking ones (ids, statuses) flow through
    # persisted rows, so nothing raw reaches the document.
    run_id = html.escape(str(run.run_id))
    goal = html.escape(str(run.goal))
    status = html.escape(run.status.value)
    termination = html.escape(
        run.termination_reason.value if run.termination_reason else "—"
    )
    status_class = "ok" if run.status is RunStatus.COMPLETED else "err"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/><title>Agent Swarm — Run Report</title>
<style>body{{font-family:system-ui;background:#10151c;color:#e6edf3;margin:20px;}}
h1{{font-size:18px;}} .meta{{color:#9aa4b2;}} .ok{{color:#4caf50;font-weight:bold;}} .err{{color:#e53935;font-weight:bold;}}</style>
</head><body>
<h1>Agent Swarm — Run Report</h1>
<div class="meta">Run ID: {run_id}</div>
<div class="meta">Goal: {goal}</div>
<div class="meta">Status: <span class="{status_class}">{status}</span></div>
<div class="meta">Termination: {termination}</div>
<div class="meta">Agents spawned: {len(run.agent_catalog)}</div>
</body></html>"""




