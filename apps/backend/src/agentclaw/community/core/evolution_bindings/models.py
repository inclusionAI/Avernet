"""Editable configuration is not a run grant. Runtime and identity are server-owned."""

from typing import Literal

from avernet_genome.mutation_scope import MutationSelector, parse_scope
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)


class DraftModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Manual(DraftModel):
    manual: Literal[True] = True

    @field_validator("manual", mode="before")
    @classmethod
    def manual_only(cls, value):
        if value is not True:
            raise ValueError("only explicit manual execution is supported")
        return value


class DraftBudget(DraftModel):
    max_usd: float = Field(ge=0, strict=True)
    max_wall_clock_s: int = Field(gt=0, strict=True)
    max_tokens: int | None = Field(default=None, ge=0, strict=True)
    max_rollouts: int | None = Field(default=None, ge=0, strict=True)


class BindingDraft(DraftModel):
    id: str = Field(min_length=1, max_length=200, pattern=r"\S")
    strategy: str = Field(min_length=1, max_length=257)
    evaluator: str = Field(min_length=1, max_length=257)
    # An evaluation plugin does not replace the platform's verification policy.
    verification_profile: str = Field(min_length=1, max_length=200)
    budget: DraftBudget
    trigger: Manual = Field(default_factory=Manual)
    parent: Literal["active"] = "active"
    allowed_genes: list[str] = Field(default_factory=list, max_length=100)
    mutation_scope: list[MutationSelector] | None = None
    params: dict[str, JsonValue] = Field(default_factory=dict)
    auto_promote_ceiling: Literal["T0", "T1", "T2"] | None = None

    @model_validator(mode="after")
    def require_scope(self):
        if self.mutation_scope is not None:
            parse_scope(self.mutation_scope)
        if not self.mutation_scope and not self.allowed_genes:
            raise ValueError("mutation scope or allowed genes required")
        return self
