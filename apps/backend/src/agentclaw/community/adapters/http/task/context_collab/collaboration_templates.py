"""Credential-free internal maintenance of the underlying DSL storage table."""

from typing import Literal

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from agentclaw.community.api.task.collaboration_template_admin import (
    CollaborationTemplateAdminProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
    CollaborationTemplatePatch,
)
from agentclaw.community.di import Injected


class CollaborationTemplateUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(
        ge=1, le=9223372036854775807, description="Current row revision."
    )
    name: str | None = Field(
        default=None, min_length=1, max_length=256, description="New display name."
    )
    description: str | None = Field(
        default=None,
        max_length=2048,
        description="New description; empty string is valid.",
    )
    status: Literal["DRAFT", "ONLINE", "OFFLINE"] | None = Field(
        default=None, description="New DRAFT/ONLINE/OFFLINE status."
    )
    dsl: str | None = Field(
        default=None,
        min_length=1,
        max_length=32768,
        description="Replacement context-collab-dsl@1 source.",
    )
    parameter_schema: dict | None = Field(
        default=None,
        description="Complete versioned mode parameter schema document.",
    )
    required_capabilities: list[str] | None = Field(
        default=None, description="Complete required capability list."
    )

    @model_validator(mode="after")
    def require_at_least_one_mutable_field(self):
        if all(
            value is None
            for value in (
                self.name,
                self.description,
                self.status,
                self.dsl,
                self.parameter_schema,
                self.required_capabilities,
            )
        ):
            raise ValueError("template update requires a field")
        return self


router = APIRouter(
    prefix="/context_collab/collaboration_templates",
    tags=["product-profiles"],
    route_class=ProductBodyLimitRoute,
)


@router.patch(
    "/{template_record_id}",
    response_model=Envelope[dict],
    summary="Update a collaboration-template row without permission checks",
)
@envelope_errors
async def update_collaboration_template(
    private_body: CollaborationTemplateUpdateRequest,
    request: Request,
    template_record_id: int = Path(gt=0, le=9223372036854775807),
    service: CollaborationTemplateAdminProtocol = Injected(
        CollaborationTemplateAdminProtocol
    ),
) -> Envelope[dict]:
    result = await service.update_record(
        template_record_id,
        private_body.expected_revision,
        CollaborationTemplatePatch(
            name=private_body.name,
            description=private_body.description,
            status=private_body.status,
            dsl=private_body.dsl,
            parameter_schema=private_body.parameter_schema,
            required_capabilities=(
                tuple(private_body.required_capabilities)
                if private_body.required_capabilities is not None
                else None
            ),
        ),
    )
    return envelope(
        {
            "template_record_id": result.template_record_id,
            "revision": result.revision,
            "definition_digest": result.definition_digest,
        },
        request,
    )
