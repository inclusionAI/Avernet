"""Domain errors raised by Skill Center operations."""

from dataclasses import asdict, dataclass
from typing import Literal

from agentclaw.community.core.errors import DomainError


class SkillOfflineError(Exception):
    """A new consumption write addressed a recoverably Offline Skill."""


class SkillNotOfflineError(Exception):
    """A Version Copy command requires the source Skill to be Offline."""


class SkillOfflineBlockedError(Exception):
    """Offline could not prove that every destructive blocker is absent."""

    def __init__(self, impact) -> None:
        super().__init__("skill offline is blocked")
        self.impact = impact


class SkillDeleteConsistencyError(RuntimeError):
    """A Skill delete could not safely converge filesystem and database state."""


class SkillAssetInUseError(RuntimeError):
    """Asset Deletion found durable references that must be removed first."""

    def __init__(self, blocker_counts: dict[str, int]) -> None:
        self.blocker_counts = {
            kind: count for kind, count in blocker_counts.items() if count > 0
        }
        super().__init__("SKILL_ASSET_IN_USE")


class SkillReferencedBySkillSetError(RuntimeError):
    """A Skill cannot be deleted while any SkillSet still references it."""

    def __init__(self, skill_set_ids: list[str]) -> None:
        super().__init__("skill is still referenced by a skill set")
        self.skill_set_ids = skill_set_ids


class LocalSkillNotFoundError(Exception):
    """A Local Skill or its authorized Bot scope is not visible to the actor."""


class LocalSkillOwnerAmbiguousError(Exception):
    """Legacy Local Skill ownership cannot be resolved without guessing."""


class LocalSkillInvalidPackageError(Exception):
    """A ZIP package is malformed or violates the Local Skill layout."""

    _PUBLIC_MESSAGES = {
        "invalid_package": "Invalid Skill package",
        "invalid_zip": "Skill package must be a valid ZIP archive",
        "unsafe_file_path": "Skill package contains an unsafe file path",
        "duplicate_file_path": "Skill package contains duplicate file paths",
        "unreadable_archive": "Skill package could not be read",
        "missing_skill_file": "Skill package must contain one SKILL.md file",
        "multiple_skill_files": "Skill package must contain exactly one SKILL.md file",
        "invalid_wrapper": "Skill package files must be under one Skill directory",
        "invalid_encoding": "SKILL.md must be UTF-8 encoded",
        "invalid_metadata": "SKILL.md must define a valid name and description",
        "wrapper_name_mismatch": "Skill directory name must match SKILL.md name",
    }

    def __init__(
        self, reason: str = "invalid_package", detail: str | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail
        self.public_message = self._PUBLIC_MESSAGES.get(
            reason, self._PUBLIC_MESSAGES["invalid_package"]
        )


class LocalSkillTooLargeError(Exception):
    """A ZIP package exceeds a published upload limit."""

    def __init__(self, reason: str = "too_large") -> None:
        self.reason = reason
        super().__init__(reason)


class LocalSkillNotReadyError(Exception):
    """The Bot cannot safely accept a mutation yet."""


class LocalSkillActiveError(Exception):
    """An active Local Skill must be explicitly deactivated before deletion."""


class LocalSkillDuplicateError(Exception):
    """A same-name Local Skill already exists; replacement is not supported."""


class LocalSkillStorageError(Exception):
    """A package persistence or compensating cleanup operation failed."""


class LocalSkillRuntimeUnavailableError(LocalSkillStorageError):
    """Runtime delivery failed before its outcome could be confirmed."""


class LocalSkillPackageOutcomeUnknownError(LocalSkillRuntimeUnavailableError):
    """A dispatched package may still affect the target."""


class SkillParameterValidationError(Exception):
    """The full Bot-level parameter object violates SKILL.md config."""


class LocalSkillRuntimeSyncError(Exception):
    """The runtime projection could not match Local Skill desired state."""


class LocalSkillEditPausedError(Exception):
    """A Bot Skill layout operation currently owns the edit lock."""


class LocalSkillEditBusyError(LocalSkillEditPausedError):
    """Another Local Skill mutation is still in progress."""


class LocalSkillLayoutRollbackError(LocalSkillEditPausedError):
    """Pool-to-Legacy layout rollback currently owns the filesystem."""


class LocalSkillEditLockUnavailableError(LocalSkillEditPausedError):
    """The distributed lock backend is unavailable, so writes fail closed."""


class ActiveSkillSetReferenceError(RuntimeError):
    """A Skill became referenced by an active custom SkillSet."""


class SkillRuntimeNameConflictError(DomainError):
    """A Skill would create an ambiguous runtime entry name."""

    def __init__(
        self,
        detail: str = "SKILL_RUNTIME_NAME_CONFLICT",
        *,
        error_code: str = "SKILL_RUNTIME_NAME_CONFLICT",
        public_message: str | None = None,
        conflicting_skill_id: str | None = None,
        conflicting_name: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.error_code = error_code
        self.public_message = public_message
        self.conflicting_skill_id = conflicting_skill_id
        self.conflicting_name = conflicting_name


class SkillEngineNotSupportedError(Exception):
    """The addressed Bot type and logical Engine cannot consume this Skill."""


class RepositoryCatalogNotFoundError(Exception):
    """A governed shared Repo Skill is not visible in this environment."""


class RepositoryCatalogSyncInProgressError(Exception):
    """The environment-wide governed Repo synchronization already has a holder."""


class RepositoryCatalogSyncFailedError(Exception):
    """The governed Repo synchronization could not finish successfully."""


class SpaceSkillGrantNotFoundError(Exception):
    """The addressed Skill is not owned by the addressed Space."""


class SpaceSkillGrantForbiddenError(Exception):
    """The actor lacks the live Skill/Space role required by the command."""


class SpaceSkillGrantMemberRequiredError(Exception):
    """A Grant target is not an active member of the owning Space."""


class SpaceSkillGrantConflictError(Exception):
    """The command conflicts with the current active Grant set."""


class SpaceSkillGrantReasonRequiredError(Exception):
    """A Space administrator transfer omitted its mandatory audit reason."""


class DraftEditLeaseNotFoundError(Exception):
    """The addressed Space Skill Draft does not exist."""


class DraftEditLeaseForbiddenError(Exception):
    """The actor has no active OWNER/MANAGER Grant for this Draft."""


class DraftEditLeaseConflictError(Exception):
    """Another editor currently holds the permanent Draft Lease."""


class DraftEditLeaseTokenRejectedError(Exception):
    """The supplied fencing token is stale or belongs to another holder."""


class SpaceSkillIdempotencyConflictError(Exception):
    """An Idempotency-Key was already bound to a different creation intent."""


class DraftNotFoundError(Exception):
    """The addressed Space Skill has no current Draft."""


class DraftFrozenError(Exception):
    """A FROZEN Draft cannot be mutated or deleted."""


class DraftRevisionConflictError(Exception):
    """The expected Draft revision is no longer current."""


class DraftAlreadyExistsError(Exception):
    """The Skill already has a current Draft for another creation request."""


class DraftFileNotFoundError(Exception):
    """The addressed file does not exist in the current Draft."""


class DraftFileNotTextError(Exception):
    """The addressed Draft file is not UTF-8 text."""


class DraftSourceNotRefreshableError(Exception):
    """Only a Draft retaining a Git snapshot source can be refreshed."""


class SkillNameChangedError(Exception):
    """A Draft mutation attempted to change the stable SKILL.md name."""


class PublicationAttemptNotFoundError(Exception):
    """The addressed Publication Attempt is absent from the Skill aggregate."""


class PublicationInProgressError(Exception):
    """The Skill already has a non-terminal Publication Attempt."""


class PublicationResultUnknownError(Exception):
    """SC submission may have succeeded, so another publish is forbidden."""


class PublicationRecoveryNotAvailableError(Exception):
    """The addressed Attempt currently has no safe recovery action."""


class PublicationRequiresNewAttemptError(Exception):
    """A clearly failed Attempt requires editing and a new Publication."""


class PublicationTaskUnavailableError(Exception):
    """The Attempt exists, but its durable execution task could not be ensured."""


# ── SkillSet control plane ────────────────────────────────────────────────
# These are ``DomainError`` subclasses so the SkillSet routers can raise the
# situation and let the HTTP adapter decide the status: the mapping lives in
# ``adapters.http.app._DOMAIN_ERROR_STATUS_MAP`` (Rule 7 — core/ is
# transport-free), and ``_domain_error_handler`` logs 5xx with a traceback, so
# the ``__cause__`` chain survives to the log instead of being replaced by a
# hand-built ``HTTPException`` at the route.
#
# Each default ``detail`` is the message the legacy ``/api/skillsets`` wire
# already published, so callers see the same body as before. Every raise site
# may override it when it has something more specific to say.


class SkillSetControlPlaneNotFoundError(DomainError):
    """The addressed Bot scope, or a canonical SkillSet inside it, is absent."""

    def __init__(self, detail: str = "Skill set not found") -> None:
        super().__init__(detail)


class SkillSetAccessDeniedError(DomainError):
    """The authenticated principal cannot mutate the addressed Bot SkillSet."""

    def __init__(self, detail: str = "Forbidden") -> None:
        super().__init__(detail)


@dataclass(frozen=True)
class CliSkillSetOwner:
    id: int
    name: str
    is_active: bool


@dataclass(frozen=True)
class ConflictingSkillSet:
    id: int | None
    name: str


@dataclass(frozen=True)
class SkillSetConflictContext:
    bot_id: str | None
    resource_type: Literal["skill", "mcp", "cli"]
    resource_id: str | None
    resource_code: str | None
    resource_name: str | None
    conflicting_skill_sets: tuple[ConflictingSkillSet, ...]

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["conflicting_skill_sets"] = [asdict(item) for item in self.conflicting_skill_sets]
        return data


class SkillSetControlPlaneConflictError(DomainError):
    """A canonical SkillSet command conflicts with desired state.

    Raised with a stable uppercase reason code (``SKILL_SET_NAME_CONFLICT``,
    ``BOT_MUTATION_BUSY``, ...) that the published wire echoes verbatim.
    """

    def __init__(
        self,
        detail: str = "Skill set operation conflict",
        *,
        cli_owner: CliSkillSetOwner | None = None,
        conflict_context: SkillSetConflictContext | None = None,
    ) -> None:
        super().__init__(detail)
        self.cli_owner = cli_owner
        self.conflict_context = conflict_context


class SkillSetRuntimeReconcileError(DomainError):
    """Runtime reconciliation failed after desired-state compensation.

    The raise sites wrap whatever the runtime call actually raised, so the
    wrapper type alone never classifies the failure: deciding whether this is
    a recoverable transient must be re-derived from the underlying cause,
    carried here as ``cause_type`` (the exception class recorded at the
    delivery boundary) and as the chained ``__cause__`` instance where the
    boundary used ``raise ... from exc``. Handlers that do not re-derive
    this classification must stay fail-closed and keep the full traceback.
    """

    def __init__(
        self,
        detail: str = "Skill set runtime sync failed",
        *,
        cause_type: type[BaseException] | None = None,
    ) -> None:
        super().__init__(detail)
        self.cause_type = cause_type


class SkillSetControlPlaneLockUnavailableError(DomainError):
    """The runtime layout edit boundary is unavailable; mutation failed closed."""

    def __init__(self, detail: str = "Skill set mutation unavailable") -> None:
        super().__init__(detail)


class SkillSetManagedResourceError(DomainError):
    """A Direct command targets a resource managed by an ordinary SkillSet."""


class ApplyDesiredStateCommittedError(RuntimeError):
    """A Manifest command committed desired state before a later step failed."""


class McpOwnerRequiredError(SkillSetAccessDeniedError):
    MESSAGE = "需由 Bot 所有者本人申请 MCP 权限"

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


class McpPermissionDeniedError(DomainError):
    """The Bot owner cannot install or activate the addressed MCP server."""

    def __init__(self, detail: str = "MCP permission denied") -> None:
        super().__init__(detail)


class McpEndpointUnavailableError(DomainError):
    """No endpoint can be safely delivered to the addressed Bot runtime."""

    def __init__(self) -> None:
        super().__init__(
            "MCP_NO_COMPATIBLE_SECURE_ENDPOINT: 当前 MCP 没有可安全下发到该 Bot "
            "的端点，请检查 MCP Center 的网络和端点配置"
        )


class McpProjectionNotDispatchedError(RuntimeError):
    """Every incomplete MCP device operation failed before being dispatched."""


class ArtifactProjectionNotDispatchedError(RuntimeError):
    """Whole-artifact projection failed before the outbound delivery started."""
