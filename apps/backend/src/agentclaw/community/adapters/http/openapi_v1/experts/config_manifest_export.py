"""Describe an expert as a manifest document — no bot is created.

The expert counterpart of ``bots/config_manifest_export``: it reads the catalog,
serializes the document the expert would contribute, and stops. No bot, no
definition, no passport application, no run.

The document is **self-contained** where a bot's is a reference. A bot export
names its source bot through ``sources.from_bot``; an expert has no such spelling
— the declarable source protocols are ``git``, ``oss`` and ``bot``, and none of
them addresses an expert. So the persona travels as inline ``content:`` and the
document declares no source at all. A consumer therefore depends on nothing
external, which is what makes it usable as a swarm agent's ``config_manifest``.

Every part of the expert the document does not carry is named in ``warnings``,
derived from the catalog row rather than from the document — which omits those
sections by construction and so can never be evidence that they were omitted.
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi_injector import Injected
from pydantic import BaseModel, Field

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    ERROR_RESPONSES,
    Envelope,
    ErrorEnvelope,
    error_example,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    require_principal,
    resolve_avernet_tenant,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.expert_catalog_service import (
    ExpertCatalogServiceProtocol,
)
from agentclaw.community.core.bot_management.manifest_seam import (
    ManifestCreationSeam,
)
from agentclaw.community.core.expert_market.export import (
    ExpertExportNotAdaptable,
    ExpertManifestExporter,
)
from agentclaw.community.core.expert_market.models import ExpertNotFoundError

router = APIRouter(
    prefix="/openapi/v1/experts",
    tags=["experts"],
    route_class=PublicAPIRoute,
    dependencies=[Depends(require_principal)],
)

Tenant = Annotated[str, Depends(resolve_avernet_tenant)]


class ExpertManifestExportResponse(BaseModel):
    """The exported document, and everything it does not carry."""

    expert_id: str = Field(description="The expert the document describes.")
    document: str = Field(
        description=(
            "A complete configuration manifest document (YAML), carrying the "
            "expert's persona as inline content and declaring no source. "
            "Accepted verbatim by create-with-manifest and by a swarm agent's "
            "`config_manifest`."
        ),
    )
    warnings: list[str] = Field(
        description=(
            "What the document does not carry, derived from the expert. Always "
            "names the declared skills, MCP and resources the document omits, "
            "and states that it depends on no external source."
        ),
    )


_EXPORT_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: ERROR_RESPONSES[404],
    422: {
        "model": ErrorEnvelope,
        "description": (
            "The expert exists but cannot be described as a self-contained "
            "document — it declares no identity, or its inlined persona "
            "exceeds the manifest document limit."
        ),
        **error_example(
            422, "expert declares no identity content, so its document would "
            "carry an empty persona"
        ),
    },
}


@router.post(
    "/{expert_id}/config-manifest/export",
    response_model=Envelope[ExpertManifestExportResponse],
    responses=_EXPORT_RESPONSES,
    operation_id="export_expert_config_manifest",
)
@envelope_errors
async def export_expert_config_manifest(
    expert_id: Annotated[
        str,
        Path(
            max_length=64,
            description="Stable expert identifier in the configured source.",
        ),
    ],
    request: Request,
    tenant: Tenant,
    catalog: ExpertCatalogServiceProtocol = Injected(ExpertCatalogServiceProtocol),
    manifest_seam: ManifestCreationSeam = Injected(ManifestCreationSeam),
) -> Envelope[ExpertManifestExportResponse]:
    """Export the expert's persona as a self-contained manifest document.

    Read-only: no bot, definition, ledger row or apply is produced. The document
    is validated with the platform's own preflight before it is returned, so
    anything this route hands back is something the platform would accept.

    The catalog read is scoped by the resolved tenant, never by caller input:
    an expert outside that scope answers exactly as an unknown one, which is what
    keeps the route from disclosing other scopes' catalogues.
    """
    value = catalog.get(tenant=tenant, expert_id=expert_id)
    try:
        exported = ExpertManifestExporter().render(expert_id=expert_id, value=value)
    except ExpertExportNotAdaptable as refusal:
        raise HTTPException(status_code=422, detail=str(refusal)) from refusal

    # Export must never hand back a document the platform would refuse. Checked
    # against the engine the catalog itself validates templates against — an
    # expert declares none of its own (``scanner.py`` checks every template as
    # ``openclaw`` / ``personal``), so that is the pair a consumer creating a bot
    # from this document will be checked against too.
    manifest_seam.preflight(
        document=exported.document,
        engine_type="openclaw",
        bot_type="personal",
    )

    return envelope(
        ExpertManifestExportResponse(
            expert_id=exported.expert_id,
            document=exported.document,
            warnings=list(exported.warnings),
        ),
        request,
    )


__all__ = ["router", "ExpertManifestExportResponse", "ExpertNotFoundError"]