"""Resolve `expert_refs` roster entries: export each named expert at submit.

Split from ``router.py`` for the same reason ``bot_refs.py`` is: a reference
entry names a catalog object rather than a document, and resolving it means
running the expert export, which reaches a service the swarm core does not own.
So it happens here in the adapter and the service receives ordinary inline specs.

Runs BEFORE the service call, and therefore before its idempotency join — the
same ordering ``bot_refs`` accepts deliberately: the reads are bounded, write
nothing, and moving the join would be a larger change than this feature warrants.

**Two deliberate divergences from ``bot_refs``**, both because an expert has no
Bot behind it:

1. No ``identity_bot_id`` is stamped. ``bot_refs`` sets it inside an
   ``if spec.kind is AgentKind.BOT`` block, defaulting to the source Bot; an
   expert has no such source, so copying that block would stamp an empty value.
   Expert agents fall through to the run-level identity source, as inline agents
   do.
2. No provenance row is written. ``RunAgentBotRef`` cites a source Bot by
   ``(bot_id, owner_id)``; an expert is addressed by ``(tenant, env,
   source_repo_id, expert_id)`` and the run catalog snapshot already carries the
   exported document verbatim.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.agentswarm.schemas import ExpertRefDTO
from agentclaw.community.api.expert_catalog_service import (
    ExpertCatalogServiceProtocol,
)
from agentclaw.community.core.agentswarm.domain.models import AgentKind, AgentSpec
from agentclaw.community.core.expert_market.export import (
    ExpertExportNotAdaptable,
    ExpertManifestExporter,
    IDENTITY_FILE_NAME,
)
from agentclaw.community.core.expert_market.models import ExpertNotFoundError


#: Where the resolver records which expert a catalog entry came from. Two keys
#: rather than one, because a reader needs both facts and only the id is an
#: address: the id says *which* catalogue row, the name is what the operator
#: recognises. The snapshot is the only place these can live — an expert has no
#: provenance table, and the manifest grammar has no open field for one.
EXPERT_REF_METADATA_KEY = "expert_ref"
EXPERT_REF_NAME_METADATA_KEY = "expert_ref_name"

def _service(request: Request, protocol: Any) -> Any | None:
    """Resolve a service off the app's injector, or ``None`` when unavailable.

    Read off ``request.app.state.injector`` rather than declared as a handler
    parameter, for the reason ``bot_refs._service`` records: the catalog is
    needed by ONE roster form, and declaring it on the handler would make every
    inline submit — and every test harness that builds this router — owe a
    binding it never uses.
    """
    injector = getattr(request.app.state, "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(protocol)
    except Exception:  # noqa: BLE001 - any resolution failure is "not wired"
        return None


def resolve_expert_refs(
    refs: list[ExpertRefDTO],
    *,
    request: Request,
    tenant: str,
) -> list[AgentSpec]:
    """Every expert reference as an inline spec, or refusal.

    One failing reference refuses all of them: a run whose roster is partly
    exportable would otherwise be created with a silently different roster than
    the caller asked for.

    The catalog is resolved once; a deployment that did not bind it refuses the
    expert-reference form rather than serving it half-resolved.
    """
    catalog = _service(request, ExpertCatalogServiceProtocol)
    if catalog is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "expert references are unavailable: this deployment did not "
                f"bind {ExpertCatalogServiceProtocol.__name__}"
            ),
        )
    exporter = ExpertManifestExporter()
    specs: list[AgentSpec] = []
    seen: set[str] = set()
    for ref in refs:
        # ``ExpertNotFoundError`` is raised by the catalog for both "no such
        # expert" and "outside this scope", which is what keeps this route from
        # disclosing another tenant's catalogue.
        value = catalog.get(tenant=tenant, expert_id=ref.expert_id)
        try:
            exported = exporter.render(expert_id=ref.expert_id, value=value)
        except ExpertExportNotAdaptable as refusal:
            raise HTTPException(status_code=422, detail=str(refusal)) from refusal
        name = ref.alias or str(value.get("name") or ref.expert_id)
        # The orchestrator resolves spawns to catalog entries by name, so a
        # repeated name makes "which agent is this?" ambiguous at spawn time.
        # The definition path refuses this for the same reason; an expert
        # roster must not be the form that lets it through.
        if name in seen:
            raise HTTPException(
                status_code=422,
                detail=f"duplicate agent name in roster: {name!r}",
            )
        seen.add(name)
        specs.append(
            AgentSpec(
                name=name,
                role=ref.role,
                instructions=ref.instructions,
                # An expert describes a persona to provision, so it is always a
                # bot-kind agent — never a silent in-process one.
                kind=AgentKind.BOT,
                engine=ref.engine or "",
                bot_type=ref.bot_type or "personal",
                # Agrees with the document's own ``identity[].type``. The
                # document is what actually decides the provisioned file; this
                # keeps the spec honest for anything that reads it instead.
                identity_file=IDENTITY_FILE_NAME,
                config_manifest=exported.document,
                # Carried on the snapshot itself so a reader can tell an expert
                # entry from an inline one, and name it in words rather than a
                # slug.
                metadata={
                    EXPERT_REF_METADATA_KEY: ref.expert_id,
                    EXPERT_REF_NAME_METADATA_KEY: str(
                        value.get("name") or ref.expert_id
                    ),
                },
            )
        )
    return specs


__all__ = ["resolve_expert_refs"]