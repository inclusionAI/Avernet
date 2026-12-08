"""Resolve `bot_refs` roster entries: export each named Bot at submit.

Split from ``router.py`` at the 1000-line module cap — this is one cohesive
adapter concern: a ``bot_refs`` entry names a Bot rather than a document, and
resolving it means exporting that Bot's configuration, which needs platform
services the swarm core may not import (D17/D35). So it happens here in the
adapter and the service receives ordinary inline specs.

This runs BEFORE the service call, and therefore before its idempotency join:
a duplicate submit carrying the same idempotency_key re-exports before joining
the existing run. Accepted deliberately (design D3) — the reads are bounded,
write nothing, and buying the join-first ordering would mean threading a
resolver into the core or moving the join, both larger changes to the submit
path than this feature warrants.
"""
from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.agentswarm.schemas import BotRefDTO
from agentclaw.community.core.agentswarm.domain.models import (
    AgentKind,
    AgentSpec,
    RunAgentBotRef,
    RunId,
    TenantId,
)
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


def _service(request: Request, protocol: Any) -> Any | None:
    """Resolve a service off the app's injector, or ``None`` when unavailable.

    Pulled from ``request.app.state.injector`` rather than declared as an
    injected parameter. The export readers are needed by ONE roster form, so
    declaring them on the handler would make every inline submit — and every
    test harness that builds this router — owe six bindings it never uses. The
    same reasoning ``openapi_v1/bot_access.py::_service`` records.
    """
    injector = getattr(request.app.state, "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(protocol)
    except Exception:  # noqa: BLE001 - any resolution failure is "not wired"
        return None


async def _export_bot_reference(
    ref: BotRefDTO,
    *,
    owner_id: str,
    request: Request,
    bot_repo: BotRepository,
    collaborators: CollaboratorRepositoryProtocol,
    script_service: BotStartupScriptServiceProtocol,
    render_screens: RenderScreenServiceProtocol,
    skill_sets: SkillSetManagementServiceProtocol,
    mcp_state: DirectActivationServiceProtocol,
) -> tuple[AgentSpec, str, str]:
    """Export one referenced Bot: its spec, catalog name, and its owner.

    The owner travels with the spec because provenance records it beside the Bot
    id — a ``bot_id`` is not globally unique, so the pair is what addresses the
    source row afterwards.
    """
    exporter = BotManifestExporter()
    try:
        source = await asyncio.to_thread(bot_repo.get_by_id_and_owner, ref.bot_id, ref.owner_id)
        checked = exporter.check(
            source=source,
            bot_id=ref.bot_id,
            owner_id=owner_id,
            is_collaborator=lambda bot_pk, user: collaborators.get_by_bot_and_user(
                bot_pk, user, get_current_env()
            )
            is not None,
        )
        source_owner_id = checked.get("owner_id") or owner_id
        source_entity_id = checked.get("entity_id") or source_owner_id
        exported = await asyncio.to_thread(
            lambda: exporter.render(
                source=checked,
                owner_id=owner_id,
                script_body=script_service.get_body(
                    entity_id=source_entity_id, bot_id=checked["bot_id"]
                ),
                render_screen_rows=tuple(
                    {"name": row.name, "cdn_url": row.cdn_url}
                    for row in render_screens.list_render_screens(
                        bot_id=checked["bot_id"],
                        owner_id=source_owner_id,
                        current_user_id=owner_id,
                    )
                ),
                skill_snapshot=skill_sets.read_apply_snapshot(
                    bot_id=checked["bot_id"],
                    owner_id=source_owner_id,
                    actor_id=owner_id,
                ),
                observations=BotExportObservations(
                    mcp_codes=frozenset(
                        mcp_state.list_installed_mcps(
                            bot_id=checked["bot_id"],
                            owner_id=source_owner_id,
                            actor_id=owner_id,
                        )
                    ),
                    has_task_nav_grants=checked.get("space_id") is not None,
                ),
            )
        )
    except BotNotExportable as refusal:
        # The exporter owns the status; a 403 and a 404 stay distinguishable so
        # a caller can tell "not yours" from "no such Bot".
        raise HTTPException(
            status_code=refusal.status_code, detail=refusal.message
        ) from refusal

    name = ref.alias or str(checked.get("bot_name") or checked["bot_id"])
    spec = AgentSpec(
        name=name,
        role=ref.role,
        instructions=ref.instructions,
        kind=ref.kind or AgentKind.BOT,
        engine=ref.engine or (checked.get("active_engine") or checked.get("engine_type") or ""),
        bot_type=ref.bot_type or checked.get("bot_type") or "personal",
        config_manifest=exported.document,
    )
    return spec, name, source_owner_id


async def resolve_bot_refs(
    refs: list[BotRefDTO],
    *,
    owner_id: str,
    request: Request,
    tenant: str,
) -> tuple[list[AgentSpec], list[RunAgentBotRef]]:
    """Every bot reference as an inline spec plus its provenance, or refusal.

    One failing reference refuses all of them: a run whose roster is partly
    exportable would otherwise be created with a silently different roster than
    the caller asked for.

    Every reader is resolved here, once, and a deployment that did not bind one
    refuses the bot-reference form rather than serving it half-resolved.

    Identity is settled per reference — the caller's own choice for that entry,
    else the Bot it was exported from. The run-level source is deliberately not
    read here: it governs only agents that have no source of their own.
    """
    deps = {
        "bot_repo": BotRepository,
        "collaborators": CollaboratorRepositoryProtocol,
        "script_service": BotStartupScriptServiceProtocol,
        "render_screens": RenderScreenServiceProtocol,
        "skill_sets": SkillSetManagementServiceProtocol,
        "mcp_state": DirectActivationServiceProtocol,
    }
    resolved: dict[str, Any] = {}
    for name, protocol in deps.items():
        service = _service(request, protocol)
        # ``None`` is never admitted as "no check needed": it means the binding
        # is missing, and half of the export is worse than refusing the form.
        if service is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "bot references are unavailable: this deployment did not "
                    f"bind {protocol.__name__}"
                ),
            )
        resolved[name] = service
    specs: list[AgentSpec] = []
    provenance: list[RunAgentBotRef] = []
    for ref in refs:
        spec, name, source_owner_id = await _export_bot_reference(
            ref, owner_id=owner_id, request=request, **resolved
        )
        if spec.kind is AgentKind.BOT:
            # An agent exported from a Bot runs as that Bot unless the caller
            # says otherwise. The run-level value is only a fallback: applying
            # it over a reference's own Bot would make an agent provision from
            # X's configuration while applying for a passport under Y.
            own = (ref.identity_bot_id or "").strip()
            spec = dataclasses.replace(
                spec, identity_bot_id=own or (ref.bot_id or "").strip()
            )
        specs.append(spec)
        # ``run_id`` is stamped by the service once the run row exists; the
        # empty value here is the same placeholder the definition path uses.
        provenance.append(
            RunAgentBotRef(
                run_id=RunId(""),
                tenant=TenantId(tenant),
                catalog_name=name,
                source_bot_id=ref.bot_id,
                source_owner_id=source_owner_id,
            )
        )
    return specs, provenance


__all__ = ["resolve_bot_refs"]
