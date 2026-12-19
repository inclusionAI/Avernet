"""Validated injected platform settings, not caller DSL overrides."""

from dataclasses import dataclass, field
from ...l4_context_primitives.task_handoff import HandoffSkillBindings
from ...errors import ContextCollabValidationError as Invalid


_MAX_TIMEOUT_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class CollaborationSettings:
    skills: HandoffSkillBindings
    limits: dict = field(
        default_factory=lambda: {
            "stage_max_attempt": 3,
            "swarm_method_max_attempt": 30,
            "max_stage_count": 1000,
            "max_task_revisions_per_stage": 10,
            "max_total_dispatches": 3000,
            "max_total_rollout_revisions": 100,
            "max_concurrency": 10,
        }
    )
    timeout_seconds: int = 3600

    def __post_init__(self):
        expected = {
            "stage_max_attempt",
            "swarm_method_max_attempt",
            "max_stage_count",
            "max_task_revisions_per_stage",
            "max_total_dispatches",
            "max_total_rollout_revisions",
            "max_concurrency",
        }
        if set(self.limits) != expected or any(
            type(v) is not int or not 1 <= v <= 10000 for v in self.limits.values()
        ):
            raise Invalid("invalid collaboration platform budgets")
        if (
            self.limits["max_stage_count"] > 1000
            or self.limits["max_total_rollout_revisions"] > 1000
            or self.limits["max_stage_count"]
            * self.limits["max_task_revisions_per_stage"]
            > 10000
        ):
            raise Invalid(
                "collaboration aggregate exceeds bounded persistence capacity"
            )
        if (
            type(self.timeout_seconds) is not int
            or not 1 <= self.timeout_seconds <= _MAX_TIMEOUT_SECONDS
        ):
            raise Invalid("invalid collaboration deadline")
