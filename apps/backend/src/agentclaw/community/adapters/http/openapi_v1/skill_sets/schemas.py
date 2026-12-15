"""Published canonical SkillSet wire models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from agentclaw.community.adapters.http.openapi_v1.schemas_runtime_projection import (
    DesiredStateResult,
    RuntimeProjectionResult,
)


class SkillSetItem(BaseModel):
    """One Bot-scoped SkillSet and its whole-set desired state."""

    id: str = Field(description="Decimal SkillSet identifier.")
    name: str = Field(description="Unique SkillSet name within this Bot.")
    description: str | None = Field(
        default=None, description="Optional SkillSet description."
    )
    is_default: bool = Field(
        description="Whether this is the immutable System Default set."
    )
    is_active: bool = Field(
        description="Whole-set desired state; ordinary sets never expose partial activation."
    )
    desired_state: DesiredStateResult | None = Field(
        default=None,
        description="Durable Desired State result when returned by a mutation.",
    )
    runtime_projection: RuntimeProjectionResult | None = Field(
        default=None,
        description="Observed Runtime convergence when returned by a mutation.",
    )


class CreateSkillSetRequest(BaseModel):
    """Create an ordinary SkillSet for the addressed Bot. It is active by default (is_active=True)."""

    name: str = Field(
        min_length=1, max_length=100, description="Unique SkillSet name within the Bot."
    )
    description: str | None = Field(
        default=None, description="Optional SkillSet description."
    )


class UpdateSkillSetRequest(BaseModel):
    """Mutable fields of an ordinary SkillSet."""

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Replacement SkillSet name.",
    )
    description: str | None = Field(
        default=None, description="Replacement SkillSet description."
    )


class SkillSetMembershipResult(BaseModel):
    """Result of an idempotent SkillSet membership command."""

    changed: bool = Field(
        description="False when the requested membership state already existed."
    )
    # Canonical handlers populate both. They stay optional at the schema
    # boundary so this additive diagnostic does not break older clients.
    desired_state: DesiredStateResult | None = Field(
        default=None,
        description="Durable Desired State result for this membership command.",
    )
    runtime_projection: RuntimeProjectionResult | None = Field(
        default=None,
        description="Observed Runtime convergence for this membership command.",
    )


class SkillSetSkillItem(BaseModel):
    """A Skill listed as a member of a SkillSet."""

    skill_id: str = Field(description="Stable decimal Skill identifier.")
    name: str = Field(description="Skill display name.")
    description: str | None = Field(
        default=None, description="Optional Skill description."
    )


class SkillSetCliItem(BaseModel):
    """A CLI supplied by a SkillSet, with catalog metadata when available."""

    cli_code: str = Field(description="Bare CLI package code.")
    name: str | None = Field(default=None, description="Catalog display name.")
    command: str | None = Field(default=None, description="Command exposed by the CLI.")
    description: str | None = Field(
        default=None, description="Catalog description of the CLI."
    )
    icon: str | None = Field(default=None, description="Catalog icon URL.")


class SkillSetMcpItem(BaseModel):
    """An explicit MCP server member of a SkillSet."""

    server_code: str = Field(description="Opaque MCP server identifier.")
    name: str = Field(description="MCP display name.")
    description: str | None = Field(
        default=None, description="Optional MCP description."
    )


class SkillSetMcpPermission(BaseModel):
    """The caller's authorization state for one explicit MCP member."""

    server_code: str = Field(description="Opaque MCP server identifier.")
    has_permission: bool = Field(description="Whether the caller may install this MCP.")
    access_level: str | None = Field(
        default=None, description="Marketplace access level."
    )
    tool_permissions: dict = Field(
        default_factory=dict, description="Per-tool authorization states."
    )


class RequestMcpPermissions(BaseModel):
    """Request missing permissions for every explicit MCP member."""

    reason: str = Field(
        default="",
        max_length=500,
        description="Optional justification for the request.",
    )


class SkillSetMcpPermissionRequest(BaseModel):
    """One reused MCP permission-application result."""

    server_code: str = Field(description="Opaque MCP server identifier.")
    success: bool = Field(description="Whether the permission request was accepted.")
    process_url: str | None = Field(
        default=None, description="Approval workflow URL when provided."
    )
    error: str | None = Field(
        default=None, description="Failure reason when the request was rejected."
    )


class SkillSetCliResourceItem(SkillSetCliItem):
    """A SkillSet CLI resource enriched with display and Caller identity information."""

    cli_name: str | None = Field(
        default=None,
        description="Display name from the catalog or Passport, falling back to the CLI code.",
    )
    cli_desc: str | None = Field(
        default=None, description="Description from the catalog or Passport."
    )
    identity_mode: Literal["owner", "caller"] | None = Field(
        default=None,
        description="Identity mode from the Passport grant, defaulting to owner.",
    )


class SkillSetResourceItem(SkillSetItem):
    """Read-only resource projection for a SkillSet."""

    mcps: list[dict] = Field(
        default_factory=list, description="MCP resources associated with the set."
    )
    clis: list[SkillSetCliResourceItem] = Field(
        default_factory=list, description="CLI members supplied by the SkillSet."
    )
