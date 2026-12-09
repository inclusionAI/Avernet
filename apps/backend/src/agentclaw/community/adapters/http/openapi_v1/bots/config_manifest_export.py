"""Read a bot's configuration as a manifest document — no bot is created.

The authoring surface for a format the platform has stored and delivered for
longer than it could be written by anything but a human. It reads the same rows
bot copy reads and emits the same document copy would persist, then stops: no
destination bot, no operation ledger row, no passport application.

The document is a *reference*: it names the source bot and the workspace rides
that reference, so a consumer depends on that bot. Every part of the source the
document does not carry is named in ``warnings``, derived from the reads rather
than from the document — which omits those sections by construction and so can
never be evidence that they were omitted.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi_injector import Injected
from pydantic import BaseModel, Field

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    BotIdPath,
    ERROR_RESPONSES,
    USER_SCOPED_403,
    Envelope,
    ErrorEnvelope,
    error_example,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import (
    OwnerIdDep,
)
from agentclaw.community.adapters.http.openapi_v1.principal import UserIdDep
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.core.bot_copy.export import (
    BotExportObservations,
    BotManifestExporter,
    BotNotExportable,
)
from agentclaw.community.core.bot_management.bot_service_protocol import (
    BotServiceProtocol,
)
from agentclaw.community.core.bot_management.manifest_seam import (
    ManifestCreationSeam,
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

router = APIRouter(prefix="/openapi/v1/bots", tags=["bots"], route_class=PublicAPIRoute)


class BotManifestExportRequest(BaseModel):
    """POST /openapi/v1/bots/{bot_id}/config-manifest/export body."""

    model_config = {"extra": "forbid"}

    excludes: list[str] = Field(
        default_factory=list,
        description=(
            "Literal workspace-relative paths to exclude from the exported "
            "document's workspace reference, e.g. ['secrets/', 'tmp/']. They "
            "ride the resources entry the document declares."
        ),
    )


class BotManifestExportResponse(BaseModel):
    """The exported document, and everything it does not carry."""

    bot_id: str = Field(description="The bot the document describes.")
    document: str = Field(
        description=(
            "A complete configuration manifest document (YAML), in the same "
            "shape bot copy produces. Accepted verbatim by `PUT "
            "…/config-manifest`, by create-with-manifest, and by a swarm "
            "agent's `config_manifest`."
        ),
    )
    warnings: list[str] = Field(
        description=(
            "What the document does not carry, derived from the source bot. "
            "Always names the workspace reference, which makes the document "
            "depend on the source bot."
        ),
    )


_EXPORT_RESPONSES: dict[int | str, dict[str, Any]] = {
    **USER_SCOPED_403,
    404: ERROR_RESPONSES[404],
    409: {
        "model": ErrorEnvelope,
        "description": (
            "The bot's configuration cannot be exported — an engine this "
            "surface does not support, or a lifecycle state with no settled "
            "configuration to describe."
        ),
        **error_example(409, "Source bot status FAILED cannot be exported"),
    },
}


@router.post(
    "/{bot_id}/config-manifest/export",
    response_model=Envelope[BotManifestExportResponse],
    responses=_EXPORT_RESPONSES,
    operation_id="export_bot_config_manifest",
)
@envelope_errors
async def export_bot_config_manifest(
    bot_id: BotIdPath,
    body: BotManifestExportRequest,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    bot_repo: BotRepository = Injected(BotRepository),
    collaborator_repository: CollaboratorRepositoryProtocol = Injected(
        CollaboratorRepositoryProtocol
    ),
    bot_script_service: BotStartupScriptServiceProtocol = Injected(
        BotStartupScriptServiceProtocol
    ),
    render_screen_service: RenderScreenServiceProtocol = Injected(
        RenderScreenServiceProtocol
    ),
    skill_set_service: SkillSetManagementServiceProtocol = Injected(
        SkillSetManagementServiceProtocol
    ),
    mcp_state: DirectActivationServiceProtocol = Injected(
        DirectActivationServiceProtocol
    ),
    manifest_seam: ManifestCreationSeam = Injected(ManifestCreationSeam),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> Envelope[BotManifestExportResponse]:
    """Export the bot's configuration as a manifest document.

    Read-only: no bot, ledger row, apply or passport application is produced.
    The document is validated with the platform's own creation preflight before
    it is returned, so anything this route hands back is something the platform
    would accept — export must never emit what a write would refuse.
    """
    exporter = BotManifestExporter()
    source = bot_repo.get_by_id_and_owner(bot_id, owner_id)
    try:
        checked = exporter.check(
            source=source,
            bot_id=bot_id,
            owner_id=owner_id,
            is_collaborator=lambda bot_pk, user: collaborator_repository.get_by_bot_and_user(
                bot_pk, user, get_current_env()
            )
            is not None,
        )
    except BotNotExportable as refusal:
        raise HTTPException(status_code=refusal.status_code, detail=refusal.message)

    source_owner_id = checked.get("owner_id") or owner_id
    source_entity_id = checked.get("entity_id") or source_owner_id
    exported = exporter.render(
        source=checked,
        owner_id=owner_id,
        script_body=bot_script_service.get_body(
            entity_id=source_entity_id, bot_id=checked["bot_id"]
        ),
        render_screen_rows=tuple(
            {"name": row.name, "cdn_url": row.cdn_url}
            for row in render_screen_service.list_render_screens(
                bot_id=checked["bot_id"],
                owner_id=source_owner_id,
                current_user_id=actor_id,
            )
        ),
        skill_snapshot=skill_set_service.read_apply_snapshot(
            bot_id=checked["bot_id"],
            owner_id=source_owner_id,
            actor_id=actor_id,
        ),
        observations=BotExportObservations(
            mcp_codes=frozenset(
                mcp_state.list_installed_mcps(
                    bot_id=checked["bot_id"],
                    owner_id=source_owner_id,
                    actor_id=actor_id,
                )
            ),
            # A bot in a business space has workflow-permission grants that the
            # copy flow's task-nav entry would clone from it.
            has_task_nav_grants=checked.get("space_id") is not None,
        ),
        excludes=tuple(body.excludes),
    )

    # Export must never hand back a document the platform would refuse. The
    # document is checked against the source bot's own engine and type, which is
    # what a consumer creating a bot of that engine will check it against too.
    manifest_seam.preflight(
        document=exported.document,
        engine_type=checked.get("active_engine") or checked.get("engine_type"),
        bot_type=checked.get("bot_type"),
    )
    return envelope(
        BotManifestExportResponse(
            bot_id=exported.bot_id,
            document=exported.document,
            warnings=list(exported.warnings),
        ),
        request,
    )


__all__ = [
    "BotManifestExportRequest",
    "BotManifestExportResponse",
    "export_bot_config_manifest",
    "router",
]