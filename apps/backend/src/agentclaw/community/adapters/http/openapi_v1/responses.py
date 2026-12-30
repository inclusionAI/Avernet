"""Response construction for the public ``/openapi/v1`` API.

Every public route returns the same :class:`Envelope` shape — on success and on
the known failure cases alike — so external callers parse one structure
everywhere. This module owns the domain-error → envelope mapping and the
:func:`envelope_errors` decorator that turns a raised domain error into an
enveloped error response with the right HTTP status, leaving unmapped
exceptions to the app's 500 handler.

The success builders (``envelope``, ``page``, ``created``, ``accepted``,
``deleted``) now live in :mod:`~...openapi_v1.response_envelopes` — the plural
name is the builders module; the singular ``response_envelope`` is the low-level
envelope/error-response primitive — and are re-exported here so existing
imports keep working.

Handlers therefore never build an :class:`Envelope` by hand for errors; they call
a builder on success and let the decorator handle the mapped failures.
"""

from __future__ import annotations

from json import JSONDecodeError

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from agentclaw.community.adapters.http.openapi_v1.error_decorator import envelope_errors as envelope_errors
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope as Envelope
from agentclaw.community.core.expert_market.models import ExpertNotFoundError, ExpertCreationError
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    CODE_ACCEPTED,
    CODE_CREATED,
    CODE_OK,
    Deleted,
    Page,
)
from agentclaw.community.adapters.http.openapi_v1.response_envelopes import (
    accepted,
    created,
    deleted,
    envelope,
    page,
)
from agentclaw.community.adapters.http.openapi_v1.response_envelope import (
    error_response,
    error_response_for,
    is_public_api,
    trace_id,
    unmapped_error_response,
)
from agentclaw.community.adapters.http.openapi_v1.errors_payloads import error_data
from agentclaw.community.core.bot_management.avatar import AvatarTooLargeError
from agentclaw.community.core.bot_management.engine_version.errors import (
    EngineVersionStageUnsupportedError, EngineVersionInstanceSelectionError,
)
from agentclaw.community.core.bot_management.errors import (
    BotCreationRetainedError,
    BotLookupAmbiguousError,
)
from agentclaw.community.api.bot_startup_script_service import (
    MAX_SCRIPT_BYTES,
    StartupScriptNotEncodableError,
    StartupScriptTooLargeError,
)
from agentclaw.community.api.bot_config_manifest_service import (
    ManifestBindingMismatchError,
    MAX_DOCUMENT_BYTES,
    ManifestNotEncodableError,
    ManifestTooLargeError,
    ManifestValidationError,
)
from agentclaw.community.api.apply_run_service import (
    ApplyInProgressError,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError,
    ContextCollabParentEventError,
    ContextCollabValidationError,
    ContextCollabVersionConflict,
)
from agentclaw.community.api.bot_cli_tool_service import (
    CliToolConflictError,
    CliToolNotFoundError,
    CliToolRefusedError,
    CliToolTooLargeError,
    CliToolUnsupportedError,
)
from agentclaw.community.adapters.http.openapi_v1.errors import (
    BotAccessRefusedError,
    BotEditLockCheckError,
    BotEditLockRequiredError,
    CallerIdentityConflictError,
    CallerIdentityForbiddenError,
    CallerIdentityInvalidError,
    CallerIdentityOpenApiError,
    DeptLookupError,
    ClusterMismatchError,
    GrantNotResolvableError,
    IamTokenUnavailableError,
    MissingPrincipalError,
    StartupScriptUnsupportedError,
    UnsupportedEngineError,
    UserIdMismatchError,
    BotAccessCheckForbiddenError,
)
from agentclaw.community.adapters.http.openapi_v1.errors_bot_create import BOT_CREATE_HTTP_ERRORS
from agentclaw.community.adapters.http.openapi_v1.errors_genome import (
    GENOME_ENVELOPE_ERROR_CODES,
    GENOME_ENVELOPE_ERRORS,
)
from agentclaw.community.adapters.http.openapi_v1.errors_managed_bots import MANAGED_BOT_HTTP_ERRORS
from agentclaw.community.adapters.http.openapi_v1.errors_source_credentials import (
    SOURCE_CREDENTIALS_ENVELOPE_ERRORS,
)
from agentclaw.community.adapters.http.openapi_v1.errors_service_publish import SERVICE_PUBLISH_ENVELOPE_ERRORS
from agentclaw.community.adapters.http.openapi_v1.errors_space import SpaceErrorCode, SpacePublicErrorMessage
from agentclaw.community.adapters.http.openapi_v1.errors_space_skill import SPACE_SKILL_ERROR_CODES, SPACE_SKILL_HTTP_ERRORS
from agentclaw.community.adapters.http.openapi_v1.task.errors_todo import (
    TODO_HTTP_ERRORS,
)
from agentclaw.community.adapters.http.openapi_v1.errors_work_order import (
    WORK_ORDER_ERROR_STATUS, WORK_ORDER_ERROR_CODES,
)
from agentclaw.community.core.bot_app_grant.errors import (
    GrantBotNotLiveError,
    GrantIdentityTooLongError,
    GrantNotFoundError,
    GrantOwnerConflictError,
)
from agentclaw.community.core.bot_collaborator.errors import (
    BotNotFoundError as CollaboratorBotNotFoundError,
    BotNotServiceTypeError,
    CannotRemoveSelfError,
    CollaboratorAlreadyExistsError,
    CollaboratorNotFoundError,
    CollaboratorSpaceMembershipError,
    InvalidCollaboratorRoleError,
    PermissionDeniedError as CollaboratorPermissionDeniedError,
)
from agentclaw.community.core.bot_management.services.bot_service import (
    BotInvalidLifecycleStateError,
    BotLimitExceededError,
    BotNameExistsError,
    BotNameInvalidError,
    BotNotFoundError,
    BotOperationNotAllowedError,
    BotPermissionError,
    BotServiceError,
    DeviceLimitError,
)
from agentclaw.community.core.bot_dormant.recycle_service import RecycleReleaseFailed
from agentclaw.community.core.bot_management.engines.restart_contract import RecycleUnavailable
from agentclaw.community.core.bot_management.bot_quota import (
    BotQuotaBusyError,
    BotQuotaExceededError,
    BotQuotaUnavailableError,
)
from agentclaw.community.core.bot_public.services.bot_public_service import (
    BotNotFoundError as BotPublicBotNotFoundError,
    BotPublicServiceError,
)
from agentclaw.community.core.channel.errors import (
    ChannelBindingConflictError,
    ChannelEditLockedError,
    ChannelModeViolationError,
    ChannelNotFoundError,
    ChannelSyncError,
)
from agentclaw.community.core.bot_management.render_screen.errors import (
    RenderScreenConflictError,
    RenderScreenNotFoundError,
)
from agentclaw.community.core.bot_chat.errors import (
    InvalidBotLogQueryError,
    SessionNotFoundError,
)
from agentclaw.community.core.bot_management.create_flow import (
    AuthStatusUnavailableError,
)
from agentclaw.community.core.bot_inventory.errors import (
    BotInventoryOperationNotAllowedError,
    BotInventoryPermissionError,
    BotInventoryUpstreamError,
)
from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError,
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
    UnknownProviderError,
)
from agentclaw.community.core.devices.services.device_filesystem import DevicePathIsNotDirectoryError
from agentclaw.community.core.cron.errors import (
    CronApiTimeoutError,
    CronRelayError,
)
from agentclaw.community.api.cli_market_service import CliMarketEntryNotFoundError
from agentclaw.community.api.acli_cli_service import (
    AcliBotNotRunningError,
    AcliCliNameMismatchError,
    AcliDefaultCliError,
    AcliEngineOutdatedError,
    AcliEngineUnsupportedError,
    AcliGrantSyncError,
    AcliMarketNotConfiguredError,
    AcliMarketUnavailableError,
    AcliOperationCancelledError,
    AcliOperationFailedError,
    AcliOperationInProgressError,
    AcliOperationNotActiveError,
    AcliOperationNotFoundError,
    AcliRequestRejectedError,
    AcliStageNotAllowedError,
    CliDeliveryNotRetryableError,
    CliDeliverySupersededError,
)
from agentclaw.community.core.caller_identity.contracts import (
    CallerCallTypeInvalidError,
    CallerIdentityAmbiguousError,
    CallerIdentityIrreversibleError,
    CallerIdentityNotFoundError,
    CallerIdentityPermissionError,
    CallerIdentityReadOnlyError,
    CallerLockEpochError,
    CallerMcpNotFoundError,
    CallerMcpSyncError,
)
from agentclaw.community.core.engine_runtime.errors import (
    EngineCallerRuntimePreparingError,
    EngineBotTypeNotSupportedError,
    EngineHistoryDepthExceededError,
    EngineSessionCursorError,
    EngineSessionScanDepthError,
    EngineCapabilityUnsupportedError,
    EngineDeviceNotReadyError,
    EngineResourceNotFoundError,
    EngineRuntimeError,
    EngineStageNotLiveError,
    EngineStageReadOnlyError,
    EngineRestartConflictError,
    EngineUpstreamError,
)
from agentclaw.community.core.gateway_principal import PrincipalVerificationError
from agentclaw.community.core.harness.errors import (
    HealthDiagnosisConflictError,
    HealthDiagnosisNotFoundError,
    HealthDiagnosisUnavailableError,
)
from agentclaw.community.core.market_favorites.errors import (
    FavoriteNotFoundError,
    FavoriteTargetInvalidError,
)
from agentclaw.community.core.spaces.errors import (
    PersonalSpaceDeletionError,
    PersonalSpaceInvariantError,
    SpaceAccessDeniedError,
    SpaceAlreadyExistsError,
    SpaceCreatorInvariantError,
    SpaceMemberAlreadyExistsError,
    SpaceMemberInvalidError,
    SpaceMemberNotFoundError,
    SpaceNameInvalidError,
    SpaceNotEmptyError,
    SpaceNotFoundError,
)

from agentclaw.community.core.mcp.errors import (
    McpConfigValueError,
    McpHeadersInvalidError,
    McpMarketUnavailableError,
    McpServerNotFoundError,
    McpSyncFailedError,
)
from agentclaw.community.core.resources.service import (
    DirectoryTooLargeError,
    DuplicateResourceError,
    FileTooLargeError,
    InvalidResourcePathError,
    ResourceNotFoundError,
)
from agentclaw.community.core.skill_center.errors import (
    LocalSkillDuplicateError,
    LocalSkillActiveError,
    LocalSkillEditBusyError,
    LocalSkillEditLockUnavailableError,
    LocalSkillEditPausedError,
    LocalSkillLayoutRollbackError,
    LocalSkillInvalidPackageError,
    LocalSkillNotFoundError,
    LocalSkillNotReadyError,
    LocalSkillOwnerAmbiguousError,
    LocalSkillRuntimeSyncError,
    LocalSkillStorageError,
    RepositoryCatalogNotFoundError,
    RepositoryCatalogSyncFailedError,
    RepositoryCatalogSyncInProgressError,
    SkillEngineNotSupportedError,
    SkillParameterValidationError,
    SkillRuntimeNameConflictError,
    SkillAssetInUseError,
    SkillSetControlPlaneConflictError,
    SkillSetControlPlaneLockUnavailableError,
    SkillSetControlPlaneNotFoundError,
    SkillSetRuntimeReconcileError,
    McpOwnerRequiredError,
    SkillSetAccessDeniedError,
    McpEndpointUnavailableError,
    McpPermissionDeniedError,
    LocalSkillTooLargeError,
)
from agentclaw.community.adapters.http.openapi_v1 import errors_skill_center
from agentclaw.community.core.services.identity import (
    InvalidIdentityEntityTypeError,
    InvalidIdentityFileTypeError,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)
from agentclaw.community.plugin_api.auth_relationship import (
    AuthRelationshipError,
)
from agentclaw.community.plugin_api.passport import PassportError
from agentclaw.community.core.errors import (
    CallbackAuthError,
    CallbackCorrelationError,
    InheritedPassportScopeError,
)
from agentclaw.community.core.task.domain.errors import (
    DispatchInProgress,
    GraphAlreadyInitializedError,
    GraphIntegrityError,
    NodeNotFoundError,
    TaskError,
    TaskArtifactContentError,
    TaskArtifactObjectNotFoundError,
    TaskArtifactStorageError,
    TaskArtifactStorageNotConfiguredError,
    TaskArtifactUploadTooLargeError,
    TaskNotFoundError,
    TaskStateError,
    TrajectoryAnalysisError,
    TrajectoryAnalysisNotConfiguredError,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_lock_service import (
    LockNotHeldError,
    LockReleaseDeniedError,
)
from agentclaw.community.core.service_bot.errors import (
    ServiceContainerConflictError,
    ServiceContainerNotFoundError,
    ServiceContainerUpstreamError,
    ServicePublicationConflictError,
    ServicePublicationGateBlockedError,
    ServicePublicationGatePendingError,
    ServicePublicationLockedError,
    ServicePublicationNotFoundError,
    ServicePublicationUnsupportedError,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
)
from agentclaw.community.plugin_api.skill_center_client import (
    SkillCenterMarketSearchError,
    SkillCenterPublishStatusError,
    SkillCenterTeamCreateError,
)

__all__ = [
    "accepted",
    "created",
    "deleted",
    "envelope",
    "error_response",
    "error_response_for",
    "is_public_api",
    "page",
    "trace_id",
    "unmapped_error_response",
]

# The envelope-code constants the pre-split module carried in its own
# namespace; existing importers (e.g. the task-callback orchestration tests)
# keep importing them from here, so the split must not drop the re-export.
__all__ += ["CODE_ACCEPTED", "CODE_CREATED", "CODE_OK", "Deleted", "Page"]


class SkillCenterMarketplaceUnavailableError(RuntimeError):
    """A public Skill Center marketplace read could not be served."""

# Domain error → (HTTP status, fixed public message). Only the specific leaf
# errors are listed; anything unmapped propagates to the app's existing 500
# handler. Messages are fixed (never ``str(exc)``) so that (a) internal
# identifiers and internal-language text never leak to external callers, and
# (b) the two 404-mapped errors are byte-for-byte identical — a caller cannot
# tell "exists but not yours/other tenant" from "does not exist".

ENVELOPE_ERRORS: dict[type[Exception], tuple[int, str]] = {
    ExpertNotFoundError: (404, "Not found"),
    ExpertCreationError: (422, "Expert cannot be created"),
    EngineVersionStageUnsupportedError: (409, "Engine version inspection supports draft only"),
    EngineVersionInstanceSelectionError: (409, "Select an existing workspace instance"),
    IamTokenUnavailableError: (401, "IAM credential is unavailable"),
    CallerIdentityInvalidError: (400, "Invalid Caller identity request"),
    CallerIdentityForbiddenError: (403, "Forbidden"),
    CallerIdentityConflictError: (409, "Caller identity target is ambiguous"),
    CallerIdentityOpenApiError: (502, "Caller identity operation failed"),
    CallerIdentityPermissionError: (404, "Not found"),
    CallerIdentityNotFoundError: (404, "Not found"),
    CallerIdentityAmbiguousError: (409, "Caller identity target is ambiguous"),
    CallerIdentityIrreversibleError: (409, "Caller identity cannot be reverted"),
    CallerIdentityReadOnlyError: (409, "Caller identity configuration is read-only"),
    CallerLockEpochError: (423, "Edit lock required"),
    CallerMcpNotFoundError: (404, "Not found"),
    CallerMcpSyncError: (502, "Caller identity synchronization failed"),
    CallerCallTypeInvalidError: (500, "Internal error"),
    AcliDefaultCliError: (409, "Default CLIs cannot be removed"),
    AcliCliNameMismatchError: (422, "Use the tool's acli market name"),
    AcliStageNotAllowedError: (422, "Only service bots take a stage"),
    AcliOperationInProgressError: (409, "Another CLI operation is in progress; try again later"),
    AcliOperationNotActiveError: (409, "No such CLI operation is running"),
    AcliOperationCancelledError: (409, "The CLI operation was cancelled"),
    AcliOperationNotFoundError: (404, "Not found"),
    AcliEngineUnsupportedError: (501, "This bot's engine does not support acli CLIs"),
    AcliBotNotRunningError: (409, "The bot has no running container"),
    AcliEngineOutdatedError: (
        409, "This bot's engine does not support CLI management yet; update its engine"
    ),
    AcliRequestRejectedError: (422, "acli rejected the request"),
    AcliOperationFailedError: (502, "The acli operation failed"),
    AcliGrantSyncError: (502, "The CLI grant could not be synchronized"),
    AcliMarketNotConfiguredError: (501, "The acli market is not configured"),
    AcliMarketUnavailableError: (502, "The acli market is unavailable"),
    CliMarketEntryNotFoundError: (404, "Not found"),
    MissingPrincipalError: (401, "Unauthorized"),
    # Byte-identical to the line above, deliberately. "You sent no principal" and
    # "your principal did not verify" must be indistinguishable, or the response
    # tells a forger whether their signature was the part that failed. The seam
    # in ``dependencies.py`` already funnels both into MissingPrincipalError; this
    # entry covers a handler that calls ``verify_principal_token`` directly, so
    # the error cannot escape the envelope as a 500.
    PrincipalVerificationError: (401, "Unauthorized"),
    # 403, not 401: the caller authenticated fine, it just asked to act for
    # someone it may not act for. Not folded into the 401s above for that
    # reason — a partner debugging an integration needs to tell "my credential
    # is wrong" from "my credential is fine but this user is not mine", and the
    # two have different fixes. The message says nothing about which user was
    # asked for; both ids are on the warning line in ``principal.py``.
    UserIdMismatchError: (403, "Forbidden"),
    BotAccessCheckForbiddenError: (403, "Forbidden"),
    **MANAGED_BOT_HTTP_ERRORS,
    SpaceAccessDeniedError: (403, "Forbidden"),
    SpaceNotFoundError: (404, "Not found"),
    SpaceMemberInvalidError: (400, "Invalid space member"),
    SpaceMemberNotFoundError: (404, "Not found"),
    SpaceNameInvalidError: (400, "Invalid space name"),
    FavoriteTargetInvalidError: (400, "Invalid favorite target"),
    FavoriteNotFoundError: (404, "Not found"),
    SpaceAlreadyExistsError: (409, "Space already exists"),
    SpaceMemberAlreadyExistsError: (409, "Space member already exists"),
    **SPACE_SKILL_HTTP_ERRORS,
    SpaceCreatorInvariantError: (409, "Space creator cannot be removed or demoted"),
    PersonalSpaceInvariantError: (409, "Personal space membership is immutable"),
    PersonalSpaceDeletionError: (
        409,
        SpacePublicErrorMessage.PERSONAL_SPACE_NOT_DELETABLE,
    ),
    SpaceNotEmptyError: (409, SpacePublicErrorMessage.SPACE_NOT_EMPTY),
    SkillCenterTeamCreateError: (
        502,
        SpacePublicErrorMessage.SKILL_CENTER_TEAM_CREATE_FAILED,
    ),
    SkillCenterMarketSearchError: (502, "Skill Center marketplace unavailable"),
    SkillCenterMarketplaceUnavailableError: (
        502,
        "Skill Center marketplace unavailable",
    ),
    SkillCenterPublishStatusError: (502, "Skill Center publish status unavailable"),
    # Staff directory infra failure (master-data service unreachable/errored).
    # 502, not 200-null: "directory down" must stay distinct from "no dept" so an
    # operator can tell the two apart; the org/user + org/dept lookups raise this
    # and ``@envelope_errors`` maps it. Fixed message — the cause is logged, never
    # returned (mirrors MissingPrincipalError keeping its reason off the wire).
    DeptLookupError: (502, "Department directory unavailable"),
    **WORK_ORDER_ERROR_STATUS,
    InvalidBotLogQueryError: (400, "Invalid log query"),
    SessionNotFoundError: (404, "Not found"),
    BotNotFoundError: (404, "Not found"),
    BotLookupAmbiguousError: (409, "Bot ID is ambiguous; provide entity_id"),
    ChannelNotFoundError: (404, "Not found"),
    ChannelSyncError: (502, "Channel synchronization failed"),
    ChannelModeViolationError: (422, "Channel mode violation"),
    ChannelBindingConflictError: (409, "Channel binding conflict"),
    # Byte-identical to the line above, deliberately. An application that could
    # tell "I hold no grant for this bot" from "no such bot" would have an
    # enumeration oracle for every bot id in the tenant, so the refusal must be
    # the *same* refusal — same status, same message, same envelope.
    GrantNotResolvableError: (404, "Not found"),
    # And byte-identical again, for the person rather than the application. The
    # seam refuses a caller below an operation's collaborator level with this,
    # and a caller who could tell "not permitted" from "no such bot" would have
    # the same enumeration oracle. Registering it here is what makes that true:
    # the app-level handler asks this table first, and an unmapped error falls
    # through to the raw ``{"detail": ...}`` shape — a *different* body from the
    # envelope a genuinely absent bot returns, which is the tell.
    BotAccessRefusedError: (404, "Not found"),
    BotEditLockRequiredError: (423, "Edit lock required"),
    BotEditLockCheckError: (500, "Internal error"),
    # Withdrawing an authorization that is not there. Shares the 404 shape with
    # an absent bot, and that is not a collision worth avoiding: an owner
    # reconciling their records needs "there was nothing to remove" to read
    # differently from "removed", which the status already gives them. Which of
    # the two 404s they hit is answerable from the bot's own endpoints.
    GrantNotFoundError: (404, "Not found"),
    # The bot went away between being resolved and the row being written.
    # Byte-identical to an absent bot, which is what it now is.
    GrantBotNotLiveError: (404, "Not found"),
    # 400, not 404: the delegation is not missing, it is unrepresentable. The
    # message names no caller-supplied value.
    GrantIdentityTooLongError: (400, "User id is too long to authorize"),
    # 409: the request is well-formed and the caller is entitled to it, but it
    # conflicts with a live authorization on another owner's same-named bot.
    # Retrying is futile and the remedy is a withdrawal, which is what a
    # conflict says and a 400 would not.
    GrantOwnerConflictError: (
        409,
        "Another authorization for this bot id is already live",
    ),
    CollaboratorBotNotFoundError: (404, "Not found"),
    # The bot-public service's own ``BotNotFoundError`` — a distinct class from
    # the bot-management and collaborator ones above, raised by the BCS
    # publish-to-users flow — is the same outcome (a missing bot addressed on a
    # public route), so it answers the same 404 the surface answers everywhere a
    # bot is addressed that does not exist.
    BotPublicBotNotFoundError: (404, "Not found"),
    # The bot-public service's own ``BotPublicServiceError`` — a server-side
    # failure of the BCS publish-to-users flow (approval-ticket submit rejected
    # by the approval service, e.g. a malformed biz_id/puid, or any other
    # invariant the service guards). Distinct from the not-found case above: the
    # bot was addressed and found, the publish itself failed. Mapped here so it
    # surfaces as a business-coded 5xx through ``@envelope_errors`` rather than
    # escaping as a bare 500; the cause is logged at the raise site.
    BotPublicServiceError: (500, "Publish failed"),
    CollaboratorPermissionDeniedError: (404, "Not found"),
    CollaboratorNotFoundError: (404, "Not found"),
    CollaboratorAlreadyExistsError: (409, "Editor already exists"),
    CannotRemoveSelfError: (409, "Use the leave operation to remove yourself"),
    BotNotServiceTypeError: (409, "Editors are not supported for this bot"),
    InvalidCollaboratorRoleError: (400, "Invalid editor role"),
    CollaboratorSpaceMembershipError: (
        409,
        "Editor must be a member of the Bot Team Space",
    ),
    RenderScreenNotFoundError: (404, "Not found"),
    RenderScreenConflictError: (409, "Render-screen mapping already exists"),
    BotPermissionError: (404, "Not found"),
    ServiceContainerNotFoundError: (404, "Not found"),
    ServiceContainerConflictError: (
        409,
        "Container is not in a valid state for this operation",
    ),
    ServiceContainerUpstreamError: (502, "Container service error"),
    HealthDiagnosisNotFoundError: (404, "Not found"),
    HealthDiagnosisConflictError: (409, "A health diagnosis is already running"),
    HealthDiagnosisUnavailableError: (502, "Health diagnosis service error"),
    ServicePublicationNotFoundError: (404, "Not found"),
    LockNotHeldError: (404, "Not found"),
    LockReleaseDeniedError: (404, "Not found"),
    BotNameExistsError: (409, "Bot name already exists"),
    AvatarTooLargeError: (400, "Avatar does not fit in Bot metadata"),
    BotNameInvalidError: (400, "Invalid bot name"),
    BotLimitExceededError: (409, "Bot creation limit reached"),
    BotQuotaExceededError: (409, "Bot quota exceeded for this Space"),
    BotQuotaBusyError: (409, "Bot quota is being updated; retry"),
    BotQuotaUnavailableError: (503, "Bot quota service unavailable"),
    DeviceLimitError: (409, "Device limit reached"),
    BotInvalidLifecycleStateError: (
        409,
        "Bot is not in a valid state for this operation",
    ),
    BotOperationNotAllowedError: (409, "Operation not supported for this bot"),
    RecycleReleaseFailed: (502, "Bot resource release failed"),
    RecycleUnavailable: (503, "Bot recycle service unavailable"),
    BotInventoryOperationNotAllowedError: (409, "Operation not supported for this bot"),
    BotInventoryPermissionError: (404, "Not found"),
    BotInventoryUpstreamError: (502, "Desktop service error"),
    ServicePublicationConflictError: (
        409,
        "Publication is not in a valid state for this operation",
    ),
    ServicePublicationUnsupportedError: (
        409,
        "Operation not supported for this bot",
    ),
    ServicePublicationLockedError: (423, "Edit lock required"),
    ServicePublicationGateBlockedError: (
        403,
        "评测未通过，无法推进发布",
    ),
    ServicePublicationGatePendingError: (
        409,
        "评测认证处理中，请稍后再试",
    ),
    ChannelEditLockedError: (423, "Edit lock required"),
    ClusterMismatchError: (400, "engine and cluster_name do not match"),
    UnsupportedEngineError: (400, "Unsupported engine"),
    **BOT_CREATE_HTTP_ERRORS,
    PassportError: (502, "Authorization service error"),
    AuthRelationshipError: (502, "Authorization relationship service error"),
    # Engine-config failures. None of these is a BotServiceError, so the base
    # mapping below does not cover them and they would otherwise escape the
    # envelope. They are also plain RuntimeError *siblings*, not a hierarchy, so
    # each documented propagation path out of EngineConfigService needs its own
    # entry — mapping one does not cover the others.
    DeviceNotBoundError: (409, "Bot has no active device"),
    # The binding row names a device provider the resolver does not know: bad
    # data on our side, never something the caller can correct.
    UnknownProviderError: (500, "Device binding is misconfigured"),
    # The provider confirms the downstream device is offline. Keep the
    # upstream-dependency 502 while distinguishing this lifecycle state.
    DeviceOfflineError: (502, "Bot device is offline"),
    # A transient provider connection failure where the device state is
    # unknown. Still 502 (upstream dependency), but with a distinct message
    # so callers can tell it apart from a permanent configuration error.
    DeviceConnectionUnavailableError: (502, "Device connection temporarily unavailable"),
    # Catch-all for other ConnInfoBuildError subclasses — upstream dependency
    # problem, hence 502 like the other downstream-service mappings.
    ConnInfoBuildError: (502, "Device service error"),
    # BaaS confirmed the bot has no active device — device still coming up, a
    # self-healing business state (see ``baas_service.get_ws_info_by_bot_uuid``:
    # NO_ACTIVE_DEVICES is logged at INFO, not ERROR). The BaaS builders and the
    # connection service already translate this leaf to ``DeviceOfflineError`` /
    # ``EngineDeviceNotReadyError`` on the routes they own, but it can reach a
    # handler un-decoded — a read path whose resolver/transport leg raises it
    # before a translator runs (e.g. ``GET .../sessions/{id}/messages`), which
    # otherwise escapes ``@envelope_errors`` and lands as a noisy, contract-less
    # ``[Unhandled exception]`` 500. Registering it here lets the app-level
    # backstop in ``app.py`` answer the same retryable 409 the connection service
    # returns for the identical error, instead of crashing — defence in depth,
    # one table two entry points. 502 ("offline") is wrong: the provider itself
    # is up, only the device is not active yet, so 409 ("not ready", retryable)
    # is the honest answer and matches ``EngineDeviceNotReadyError``.
    BaasNoActiveDevicesError: (409, "Bot device is not ready"),
    # The passport service answered with nothing at all — upstream problem, not
    # a caller mistake, and not an unhandled crash.
    AuthStatusUnavailableError: (502, "Authorization service error"),
    JSONDecodeError: (500, "Malformed engine configuration"),
    # Resources domain errors — ValueError subclasses raised by the slim
    # core/resources/service.py. Mapped here so the openapi_v1 resources router
    # lets them propagate to @envelope_errors instead of hand-translating with
    # str(exc), which would leak internal ids/paths to external callers.
    DuplicateResourceError: (409, "Resource already exists"),
    ResourceNotFoundError: (404, "Not found"),
    # The message says the path was rejected but not what the server made of it:
    # echoing the caller's path back, or naming the segment that failed, turns a
    # rejection into a probe for how addresses are resolved.
    InvalidResourcePathError: (400, "Invalid resource path"),
    LocalSkillNotFoundError: (404, "Not found"),
    SkillSetControlPlaneNotFoundError: (404, "Not found"),
    McpOwnerRequiredError: (403, McpOwnerRequiredError.MESSAGE),
    SkillSetAccessDeniedError: (403, "Forbidden"),
    McpEndpointUnavailableError: (
        422,
        "当前 MCP 没有可安全下发到该 Bot 的端点，请检查 MCP Center 的网络和端点配置",
    ),
    McpPermissionDeniedError: (403, "Forbidden"),
    SkillSetControlPlaneConflictError: (
        409,
        "SkillSet state conflicts with this operation",
    ),
    # 409, not 503. Two of this error's three raise sites are a lease this
    # request held being lost mid-mutation, and the third is the fence refusing
    # to be taken — in every one of them the service is up and answering, and
    # the command simply lost a race for one Bot's fence. A 503 would tell
    # proxies and client retry layers the whole surface is out of rotation over
    # a per-Bot conflict. The internal /api/skillsets mapping in
    # ``adapters.http.app`` answers 409 for the same reason.
    SkillSetControlPlaneLockUnavailableError: (409, "Another SkillSet mutation holds this Bot's fence"),
    SkillSetRuntimeReconcileError: (502, "Skill runtime synchronization failed"),
    LocalSkillOwnerAmbiguousError: (409, "Ambiguous Local Skill owner"),
    LocalSkillInvalidPackageError: (400, "Invalid Skill package"),
    LocalSkillNotReadyError: (409, "Bot is not ready"),
    LocalSkillActiveError: (409, "Skill is active"),
    SkillAssetInUseError: (409, "Skill is still in use"),
    LocalSkillDuplicateError: (409, "Local Skill already exists"),
    LocalSkillTooLargeError: (413, "Skill package is too large"),
    LocalSkillStorageError: (502, "Skill storage operation failed"),
    SkillParameterValidationError: (422, "Skill parameters are invalid"),
    LocalSkillRuntimeSyncError: (502, "Skill runtime synchronization failed"),
    LocalSkillEditBusyError: (409, "Another Skill update is in progress"),
    LocalSkillLayoutRollbackError: (409, "Skill layout rollback is in progress"),
    LocalSkillEditLockUnavailableError: (503, "Skill update service is temporarily unavailable"),
    LocalSkillEditPausedError: (409, "Skill layout is being updated"),
    SkillRuntimeNameConflictError: (409, "Skill runtime name conflicts with another Skill"),
    SkillEngineNotSupportedError: (409, "Skill is not supported by this bot type and engine"),
    RepositoryCatalogNotFoundError: (404, "Not found"),
    RepositoryCatalogSyncInProgressError: (409, "Repository synchronization is already in progress"),
    RepositoryCatalogSyncFailedError: (502, "Repository synchronization failed"),
    **errors_skill_center.SKILL_CENTER_ENVELOPE_ERRORS,
    **SERVICE_PUBLISH_ENVELOPE_ERRORS,
    **SOURCE_CREDENTIALS_ENVELOPE_ERRORS,
    **GENOME_ENVELOPE_ERRORS,
    **TODO_HTTP_ERRORS,
    FileTooLargeError: (413, "File too large for preview"),
    # download-dir: one fixed message for all three caps (per-file / count / total).
    DirectoryTooLargeError: (413, "Directory too large to download"),
    # Startup script (issue #926): the body is refused at write time so a
    # caller learns the limit instead of hitting it inside a container. The
    # limit is interpolated from the constant rather than typed as a literal so
    # the message cannot drift from what the service actually enforces — and
    # unlike ``str(exc)`` it carries no caller data or internal path, which is
    # what the fixed-message rule above is protecting against.
    # A body JSON accepted but UTF-8 cannot encode — a lone surrogate. The
    # caller's input, so a 400, not the 500 an unmapped encode error would give.
    StartupScriptNotEncodableError: (400, "Startup script is not valid UTF-8"),
    StartupScriptTooLargeError: (
        413,
        f"Startup script exceeds the {MAX_SCRIPT_BYTES}-byte limit",
    ),
    # ... and refused outright for a bot whose container cannot run one,
    # rather than stored where it would silently never execute.
    StartupScriptUnsupportedError: (
        409,
        "Startup script is not supported for this bot",
    ),
    # Config manifest (issue #1469). The 422 is the all-or-nothing refusal, and
    # it is one of only two errors on this surface that carry ``data``: the
    # fixed message says a document was refused, and ``data.violations`` names
    # each offending entry and the rule it broke. Those come from the caller's
    # own document — locations and rule names — never from an internal path or
    # another tenant's data, which is what the fixed-message rule protects.
    ManifestValidationError: (422, "Config manifest is invalid"),
    ManifestTooLargeError: (
        413,
        f"Config manifest exceeds the {MAX_DOCUMENT_BYTES}-byte limit",
    ),
    ManifestNotEncodableError: (400, "Config manifest is not valid UTF-8"),
    # Applies are serialized per bot, so a second one arriving while the first
    # holds the lock is an ordinary, retryable state — not an internal error.
    # Unregistered, ``@envelope_errors`` re-raised it and the caller got a 500
    # where the route's own documentation promises a 409.
    ManifestBindingMismatchError: (409, "Bound Manifest changed"),
    ApplyInProgressError: (409, "An apply is already running for this bot"),
    # W9's CLI tools. ``Refused`` is 422 rather than 400 for the reason the
    # manifest's own validation error is: the request was well-formed and the
    # platform refused what it *named* — an unmatched digest, an absent archive
    # member, a binary for another architecture, or an engine that would not
    # take it. The message is fixed; the reason rides the envelope's detail.
    CliToolNotFoundError: (404, "Not found"),
    CliToolConflictError: (409, "The bot already has a CLI tool with this name"),
    CliToolUnsupportedError: (409, "This bot's engine cannot take CLI tools"),
    CliToolRefusedError: (422, "The CLI tool could not be installed"),
    CliToolTooLargeError: (413, "The uploaded CLI tool is too large"),
    # Identity domain errors — ValueError subclasses raised by IdentityService
    # validate_entity_type / validate_file_type.
    InvalidIdentityEntityTypeError: (400, "Invalid entity type"),
    InvalidIdentityFileTypeError: (400, "Invalid file type"),
    # ── Engine-runtime (Track C) ──────────────────────────────────────────
    # Ordering inside this block is load-bearing: ``EngineRuntimeError`` is the
    # base of every ``Engine*`` error below it and is listed AFTER them.
    # ``test_engine_runtime_base_does_not_swallow_its_leaves`` finds the leaves
    # by scanning the errors module and its ``__all__``, so a new one is covered
    # here without editing any list — but it must still be given an entry below.
    # Lookup returns on the first isinstance match in insertion order, so a base
    # placed first would swallow every leaf under it — the trap recorded in the
    # Track B gotchas.
    #
    # The three ``DeviceAdapter*`` errors are *siblings*, not a hierarchy
    # (``TimeoutError`` and two independent ``ValueError`` subclasses —
    # ``plugin_api/device_adapter_transport.py``), so each needs its own entry
    # and their relative order does not matter. Do not assume otherwise: a
    # comment here previously claimed EndpointNotFound subclassed HTTPStatus,
    # which is false and would have justified a wrong "fix" to the ordering.
    #
    # The two 501s are distinct answers to distinct questions and must not be
    # merged: one is "your bot's engine does not offer this", answerable from
    # the capabilities endpoint; the other is "this operation is not offered for
    # your bot's type", which capabilities cannot tell you.
    EngineBotTypeNotSupportedError: (
        501,
        "Not supported for this bot type",
    ),
    EngineCapabilityUnsupportedError: (
        501,
        "Not supported by this bot's engine; see the engine capabilities endpoint",
    ),
    # Retryable: cold, dormant or restarting. Distinct from 404 (the bot IS the
    # caller's) and from 500 (nothing is broken).
    EngineCallerRuntimePreparingError: (409, "Caller runtime is preparing"),
    EngineDeviceNotReadyError: (409, "Bot device is not ready"),
    # NOT retryable as-is: the named stage has no live runtime (nothing
    # validating for verify, nothing released for online, or a published stage
    # named on a personal bot). Distinct from the masked 404 deliberately — the
    # operator adjudication has already run, and an operator may fix a stage by
    # publishing — and from "device not ready", which promises a retry will
    # eventually succeed.
    EngineStageNotLiveError: (409, "No live runtime at the requested stage"),
    # A write addressed to a published runtime. 409 like the two above, and a
    # *separate* answer from both: "no live runtime" would send the caller off to
    # publish one and retry, which would not help, and the caller is entitled to
    # the operation — it is the addressed runtime that does not take writes.
    # Deliberately not a 200 with a no-op flag either: automation that checks the
    # status code would record the write as landed.
    EngineStageReadOnlyError: (409, "The requested stage is read-only"),
    # An out-of-range page argument, so it joins the 422 FastAPI already returns
    # for page_size > 100 rather than inventing a status. Needs a mapped entry
    # rather than a bare HTTPException: app-level handlers replace an unmapped
    # message with the bare HTTP reason phrase, and "Unprocessable Entity" would
    # not tell the caller a depth limit is what they hit.
    EngineHistoryDepthExceededError: (
        422,
        "Requested page is deeper than the message history this endpoint serves",
    ),
    # Byte-identical to the other 404s above, so an engine-side missing resource
    # cannot be distinguished from a bot that is not the caller's.
    EngineResourceNotFoundError: (404, "Not found"),
    EngineSessionCursorError: (422, "Invalid session source cursor or window"),
    EngineSessionScanDepthError: (422, "Session source scan depth limit reached; more sessions may exist"),
    EngineRestartConflictError: (409, "Engine restart conflicts with existing connections"),
    EngineUpstreamError: (502, "Engine service error"),
    # Base of the Engine* errors above — LAST of its group.
    EngineRuntimeError: (500, "Internal error"),
    # Cron upstream fallback; mapped_error_response preserves the relay's
    # explicit business statuses. The timeout subclass keeps its own mapping.
    CronApiTimeoutError: (504, "Cron relay timed out"),
    CronRelayError: (502, "Cron relay service error"),
    # Transport errors that reach a handler without the relay translating them
    # (e.g. a future caller using the transport directly). The relay already
    # converts the first two; these are the backstop.
    DeviceAdapterTimeoutError: (504, "Engine request timed out"),
    DeviceAdapterEndpointNotFoundError: (404, "Not found"),
    # A sibling of the entry above, not its base — see the block comment. Order
    # between these two is therefore free.
    DeviceAdapterHTTPStatusError: (502, "Engine service error"),
    # MCP category (Track B). These share no base with BotServiceError, so their
    # order among themselves is free — but they must sit above the BotServiceError
    # fallback like everything else. Fixed public messages: the header-validation
    # and value errors carry internal-language text (the validator answers in
    # Chinese), which is exactly what the fixed-message rule keeps from leaking.
    # 404 message is byte-identical to the bots not-found so existence can't be
    # probed. The two upstream failures are 502 (downstream problem), matching how
    # PassportError / ConnInfoBuildError are mapped above.
    McpServerNotFoundError: (404, "Not found"),
    McpHeadersInvalidError: (400, "Invalid MCP headers"),
    McpConfigValueError: (400, "Invalid MCP configuration"),
    McpSyncFailedError: (502, "Device sync failed"),
    McpMarketUnavailableError: (502, "MCP service error"),
    # Base class LAST: the bot mappings above subclass BotServiceError (the
    # resources, identity, MCP, and engine-runtime entries are separate
    # hierarchies that never match a bot error), and
    # the lookup returns on the first isinstance match in insertion order, so the
    # specific mappings still win. Services raise the bare base for device,
    # persistence, and downstream failures — without this the decorator would
    # re-raise and the app's catch-all would answer with {"detail": ...}, which
    # is not an Envelope and breaks the public contract.
    BotCreationRetainedError: (500, "Bot creation retained for retry"),
    BotServiceError: (500, "Internal error"),
    # Task goal-driven execution framework: the task / callback endpoints raise
    # these domain errors and let ``@envelope_errors`` map them, so the router
    # stays a thin protocol layer (no hand-rolled ``HTTPException`` for domain
    # failures). ``TaskError`` is not a ``DomainError`` — it has no app-level
    # handler — so every task subclass that can reach a handler needs an entry
    # here (concrete leaves first, ``TaskError`` base last as a 500 fallback) or
    # it would escape the envelope as a bare 500. ``CallbackAuthError`` /
    # ``CallbackCorrelationError`` ARE ``DomainError`` (already in the app's
    # ``_DOMAIN_ERROR_STATUS_MAP``) but are mapped here too so the decorator owns
    # them directly; only task code raises them. Discovery's unexpected-failure
    # catch-all raises generic ``InternalError`` (also a ``DomainError``), which
    # is NOT mapped here — it re-raises out of ``@envelope_errors`` to the app's
    # ``DomainError`` handler, keeping this table task-specific.
    TaskNotFoundError: (404, "Not found"),
    NodeNotFoundError: (404, "Not found"),
    GraphAlreadyInitializedError: (409, "Task graph already exists"),
    GraphIntegrityError: (409, "Graph integrity violated"),
    TaskStateError: (409, "Illegal state transition"),
    # S6 concurrent dispatch contract: mapped before ``TaskError`` and given a
    # Retry-After hint by mapped_error_response.
    DispatchInProgress: (409, "Dispatch in progress"),
    CallbackAuthError: (401, "Unauthorized"),
    CallbackCorrelationError: (400, "Bad request"),
    # Trajectory analysis (REQ-8 / 决策 #10/#14). Two distinct statuses, two
    # distinct operator fixes: 503 = the deployment never configured the analysis
    # bot_id (``TrajectoryAnalysisNotConfiguredError`` — fix user_config
    # ``task_trajectory.analysis_bot_id``); 504 = the bot was configured but the
    # synchronous call timed out / failed / returned an unparseable response
    # (``TrajectoryAnalysisError``). Both NO-backfill (the analyzer never returned
    # a usable ``TrajectoryAnalysis`` → the service must not overwrite the
    # persisted value). Listed BEFORE the ``TaskError`` base — both subclass it,
    # and ENVELOPE_ERRORS returns on the first isinstance match in insertion order.
    TrajectoryAnalysisNotConfiguredError: (503, "Trajectory analysis bot is not configured"),
    TrajectoryAnalysisError: (504, "Trajectory analysis failed"),
    # Artifact report contract violations (spec 2026-10-20 §4): attempt 失配等在
    # relay 回调解析/发布路径抛给客户端的是请求问题,落 422 而非 TaskError 500 兜底
    # (列在 TaskError 基类之前,同上 trajectory leaves)。
    TaskArtifactContentError: (422, "Invalid artifact report"),
    # OBJECT_FILE 上传/下载(spec 2026-10-26 修订):四个状态对应四个不同的运维
    # 动作——413 调大 task_artifact_storage.max_upload_mb / 分块通道;502 查对象存储
    # 本身;503 修列绑定(task_artifact_storage 块);404 行未知或对象已被清理。列在
    # ``TaskError`` 基类之前(同上 trajectory leaves;ENVELOPE_ERRORS 首个 isinstance
    # 命中即返回)。
    TaskArtifactUploadTooLargeError: (413, "Artifact upload exceeds configured size cap"),
    TaskArtifactObjectNotFoundError: (404, "Artifact object not found"),
    TaskArtifactStorageNotConfiguredError: (503, "Task artifact object storage is not configured"),
    TaskArtifactStorageError: (502, "Task artifact object storage failed"),
    TaskError: (500, "Internal error"),
    # BBS context collaboration protocol (spec 2026-11-09 §6). Leaf rows for
    # every error the service/repository raises at the three delivery routes.
    # The ENVELOPE_ERRORS table has no rows for the ``ValidationError`` /
    # ``NotFound`` / ``Conflict`` bases these subclass, and the app-level
    # ``_DOMAIN_ERROR_STATUS_MAP`` matches on exact type — a subclass would
    # otherwise fall through to the 500 catch-all. Fixed messages per the
    # table rule: no caller data, no internal ids.
    ContextCollabNotFoundError: (404, "Not found"),
    ContextCollabVersionConflict: (409, "Context version conflict"),
    ContextCollabValidationError: (422, "Invalid context collab request"),
    ContextCollabParentEventError: (422, "Parent event not found"),
    DevicePathIsNotDirectoryError: (400, "Path is not a directory"),
    # Raw ``httpx`` escapes: upstream HTTP calls no service translated. An
    # ``HTTPStatusError`` answered a non-2xx status; a ``RequestError`` (timeout,
    # dropped connection) never got an answer at all. Either way the caller is
    # not at fault on the read paths, so both join the fixed-message 502 upstream
    # family; upstream detail never reaches the wire. Device-level 404s never
    # arrive (every provider returns ``None`` first — absence is empty content).
    httpx.HTTPStatusError: (502, "Upstream service error"),
    httpx.RequestError: (502, "Upstream service error"),
}
# Most public categories retain the ordinary ``xxx000`` business code; the
# explicit overrides below expose a stable actionable subcode instead.
ENVELOPE_ERROR_CODES: dict[type[Exception], int] = {
    EngineCallerRuntimePreparingError: 409113,
    PersonalSpaceDeletionError: SpaceErrorCode.PERSONAL_SPACE_NOT_DELETABLE,
    SpaceNotEmptyError: SpaceErrorCode.SPACE_NOT_EMPTY,
    SkillCenterTeamCreateError: SpaceErrorCode.SKILL_CENTER_TEAM_CREATE_FAILED,
    **SPACE_SKILL_ERROR_CODES,
    **WORK_ORDER_ERROR_CODES,
    LocalSkillOwnerAmbiguousError: 409104,
    LocalSkillInvalidPackageError: 400101,
    LocalSkillNotReadyError: 409101,
    LocalSkillActiveError: 409102,
    SkillAssetInUseError: 409105,
    LocalSkillDuplicateError: 409103,
    LocalSkillTooLargeError: 413101,
    LocalSkillStorageError: 502101,
    SkillParameterValidationError: 422101,
    ManifestValidationError: 422109,
    ApplyInProgressError: 409109,
    ManifestBindingMismatchError: 409112,
    **GENOME_ENVELOPE_ERROR_CODES,
    CliToolConflictError: 409110,
    CliToolUnsupportedError: 409111,
    AcliEngineUnsupportedError: 501001,
    CliToolRefusedError: 422110,
    CliToolTooLargeError: 413110,
    LocalSkillRuntimeSyncError: 502102,
    SkillRuntimeNameConflictError: 409106,
    SkillEngineNotSupportedError: 409107,
    RepositoryCatalogSyncInProgressError: 409108,
    RepositoryCatalogSyncFailedError: 502103,
    **errors_skill_center.SKILL_CENTER_ENVELOPE_ERROR_CODES,
    SkillSetControlPlaneLockUnavailableError: 409209,
    McpOwnerRequiredError: 403201,
    SkillSetAccessDeniedError: 403201,
    McpEndpointUnavailableError: 422211,
    McpPermissionDeniedError: 403202,
    ServicePublicationGateBlockedError: 403210,
    ServicePublicationGatePendingError: 409210,
}

def mapped_error_response(exc: Exception, request: Request) -> JSONResponse | None:
    """The enveloped response for ``exc``, or ``None`` if it is not mapped.

    Shared by :func:`envelope_errors` and the app-level backstop in ``app.py``,
    so one table decides an error's public status and message no matter *where*
    it was raised. That matters because a handler decorator only sees failures
    inside the handler: a mapped error raised in a **dependency** — the auth seam
    being the one every public route has — is raised before the handler runs and
    would otherwise be answered as a 500.

    Returns on the first ``isinstance`` match in insertion order, so a specific
    leaf listed before its base class still wins.
    """
    if isinstance(exc, DispatchInProgress):
        return error_response_for(
            409,
            "Dispatch in progress",
            request,
            headers={"Retry-After": "10"},
        )
    if isinstance(exc, InheritedPassportScopeError):
        return error_response_for(403, exc.detail, request)
    if isinstance(exc, CliDeliveryNotRetryableError):
        return error_response_for(409, exc.detail, request, code=409212)
    if isinstance(exc, CliDeliverySupersededError):
        return error_response_for(409, exc.detail, request, code=409213)
    if isinstance(exc, SkillSetControlPlaneConflictError):
        code, message = errors_skill_center.SKILL_SET_CONFLICT_CODES.get(
            str(exc), (409000, "SkillSet state conflicts with this operation")
        )
        return error_response_for(409, message, request, code=code, data=error_data(exc))
    if isinstance(exc, CronRelayError) and exc.error_code in (400, 403, 409):
        # These are domain rejections (including a non-ACTIVE device), not
        # engine outages. Use the fixed HTTP phrase, never internal error text.
        return unmapped_error_response(exc.error_code, request)
    for error_type, (http_status, message) in ENVELOPE_ERRORS.items():
        if isinstance(exc, error_type):
            if error_type is BotOperationNotAllowedError and str(exc) == "不能删除首个创建的 Bot，该 Bot 受保护":
                message = "该 Bot 是你首个创建的 Bot，受系统保护，无法删除。"
            return error_response_for(
                http_status,
                message,
                request,
                code=ENVELOPE_ERROR_CODES.get(error_type),
                data=error_data(exc),
                headers={"Retry-After": "3"} if isinstance(exc, EngineCallerRuntimePreparingError) else None,
            )
    return None
