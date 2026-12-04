"""Version 1 control request DTOs shared by ingress and independent service.

These are protocol contracts, not scheduling, login or platform implementations.
Identity fields are forbidden; the system principal and resolved Bot supply them.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class BindingsBody(BaseModel):
    """Replace this Bot's complete strategy bindings using an If-Match precondition."""

    model_config = ConfigDict(extra="forbid")
    bindings: list[dict[str, Any]] = Field(
        max_length=100,
        description="Complete binding list; each record is validated by the Evolution binding contract.",
    )


class RunBody(BaseModel):
    """Start a run from an existing binding; the header supplies its idempotency key."""

    model_config = ConfigDict(extra="forbid")
    binding_id: str = Field(min_length=1, max_length=200, description="ID of this Bot's configured binding.")
    params: dict[str, Any] | None = Field(
        default=None,
        description="Optional per-run strategy parameters, validated against the registered schema.",
    )
    budget: dict[str, Any] | None = Field(
        default=None, description="Optional per-run budget override; cannot exceed the binding ceiling."
    )


class CancelBody(BaseModel):
    """Request cancellation without deleting the run or its execution evidence."""

    model_config = ConfigDict(extra="forbid")
    reason: str = Field(
        default="user requested cancellation",
        max_length=500,
        description="Auditable cancellation reason; must not include credentials or private conversation text.",
    )


class ReviewBody(BaseModel):
    """Approve or reject one open review item; the decision is audited with its reason."""

    model_config = ConfigDict(extra="forbid")
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="Why this decision was made; never include credentials or private conversation text.",
    )
    override_stale_parent: bool = Field(
        default=False,
        description="Promote even though `active` moved since verification; audited and not yet applied.",
    )


class AuthorizePromotionBody(BaseModel):
    """Authorize the exact reviewed snapshot, without changing its verdict."""

    model_config = ConfigDict(extra="forbid")
    revision_id: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$", description="Exact candidate revision confirmed by the operator."
    )
    parent_revision_id: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$", description="Frozen parent; stale override is forbidden."
    )
    reason: str = Field(
        min_length=1,
        max_length=1000,
        description="Human authorization reason; no secrets or private conversation text.",
    )


class ApplyCandidateBody(BaseModel):
    """Apply only an existing immutable human authorization."""

    model_config = ConfigDict(extra="forbid")
    authorization_id: str = Field(
        pattern=r"^[0-9a-f]{32}$", description="Existing authorization for this exact candidate."
    )


class StrategyCatalogItem(BaseModel):
    """Public selection metadata; never contains an image, source code or credentials."""

    id: str = Field(
        description="Namespaced strategy identifier. Pair it with the version to select a release."
    )
    version: str = Field(description="Registered version of this strategy.")
    enabled: bool = Field(
        description="Whether this strategy version is enabled; registration alone does not enable it."
    )
    conformance: str = Field(
        description="Conformance check status for this strategy version, such as pending."
    )
    needs: dict[str, dict[str, Any]] = Field(
        description="Capabilities requested by the strategy, keyed by versioned capability name."
    )
    params_schema: dict[str, Any] | None = Field(
        description="JSON Schema for strategy parameters, or null if none was declared."
    )
    mutation_capability: list[dict[str, Any]] | None = Field(
        description="Declared mutation targets and operations, or null if unspecified. This declaration does not grant write permission."
    )


class StrategyCatalog(BaseModel):
    """Strategy releases visible in the current catalog, including releases not yet enabled."""

    strategies: list[StrategyCatalogItem] = Field(
        description="Registered strategy versions; empty when none are visible."
    )


class EvaluatorCatalogItem(BaseModel):
    """One registered evaluator version and the part of a Bot it assesses."""

    id: str = Field(
        description="Namespaced evaluator identifier. Pair it with the version to select a release."
    )
    version: str = Field(description="Registered version of this evaluator.")
    gene: str = Field(
        description="Bot genome component assessed by the evaluator, such as persona or skills."
    )
    enabled: bool = Field(
        description="Whether this evaluator version is enabled; registration alone does not enable it."
    )
    conformance: str = Field(
        description="Conformance check status for this evaluator version, such as pending."
    )


class EvaluatorCatalog(BaseModel):
    """Evaluator releases visible in the current catalog, including releases not yet enabled."""

    evaluators: list[EvaluatorCatalogItem] = Field(
        description="Registered evaluator versions; empty when none are visible."
    )
