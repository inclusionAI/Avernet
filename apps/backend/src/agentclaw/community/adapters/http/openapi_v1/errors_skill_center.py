"""Transport mappings for Skill Center and SkillSet errors."""

from agentclaw.community.core.skill_center.reference_contract import (
    ReferenceBatchSizeError,
    ReferenceIdempotencyConflictError,
    ReferenceNotFoundError,
    ReferenceTaskUnavailableError,
    ReferenceValidationError,
)
from agentclaw.community.core.skill_center.skill_center_sync_contract import (
    SkillCenterSyncInProgressError,
    SkillCenterSyncUnavailableError,
)


class SkillCenterMarketplaceUnavailableError(RuntimeError):
    """A public Skill Center marketplace read could not be served."""


SKILL_CENTER_ENVELOPE_ERRORS: dict[type[Exception], tuple[int, str]] = {
    ReferenceBatchSizeError: (
        422,
        "Reference requires between one and twenty unique Skills",
    ),
    ReferenceIdempotencyConflictError: (
        409,
        "Idempotency key was reused with a different request",
    ),
    ReferenceNotFoundError: (404, "Not found"),
    ReferenceTaskUnavailableError: (
        503,
        "Reference task service is temporarily unavailable",
    ),
    ReferenceValidationError: (422, "Invalid Reference request"),
    SkillCenterSyncInProgressError: (
        409,
        "Skill Center synchronization is already in progress",
    ),
    SkillCenterSyncUnavailableError: (
        503,
        "Skill Center synchronization is temporarily unavailable",
    ),
}

SKILL_CENTER_ENVELOPE_ERROR_CODES: dict[type[Exception], int] = {
    ReferenceBatchSizeError: 422204,
    ReferenceIdempotencyConflictError: 409305,
    ReferenceTaskUnavailableError: 503000,
    SkillCenterSyncInProgressError: 409314,
    SkillCenterSyncUnavailableError: 503314,
}


SKILL_SET_CONFLICT_CODES: dict[str, tuple[int, str]] = {
    "RESOURCE_DIRECT_ACTIVE": (409201, "Resource is directly active"),
    "RESOURCE_MANAGED_BY_SKILL_SET": (409202, "Resource is managed by a SkillSet"),
    "RESOURCE_MANAGED_BY_PLATFORM_POLICY": (
        409210,
        "Resource is managed by the platform Default policy",
    ),
    "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET": (409203, "Resource belongs to another SkillSet"),
    "SYSTEM_DEFAULT_IMMUTABLE": (409204, "System Default SkillSet is immutable"),
    "SKILL_SET_ACTIVE": (409205, "Active SkillSet cannot be deleted"),
    "SKILL_SET_NAME_CONFLICT": (409206, "SkillSet name already exists"),
    "IDEMPOTENCY_KEY_REUSED": (409207, "Idempotency key was reused with a different request"),
    "BOT_MUTATION_BUSY": (409208, "Another SkillSet mutation is in progress"),
    "SKILL_SET_STATE_CHANGED_RETRY": (409211, "SkillSet state changed; retry the request"),
}


__all__ = [
    "SKILL_SET_CONFLICT_CODES",
    "SKILL_CENTER_ENVELOPE_ERROR_CODES",
    "SKILL_CENTER_ENVELOPE_ERRORS",
    "SkillCenterMarketplaceUnavailableError",
]
