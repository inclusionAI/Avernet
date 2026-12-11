"""Semantic failures for the Todo workbench domain."""

from agentclaw.community.core.errors import (
    Conflict,
    Forbidden,
    InternalError,
    NotFound,
    Unauthorized,
    ValidationError,
)


class TodoNotFoundError(NotFound):
    """The requested Todo does not exist in the current tenant/environment."""


class TodoStateConflictError(Conflict):
    """The requested mutation is not legal in the Todo's current state."""


class TodoCancelForbiddenError(Forbidden):
    """The caller is neither the Todo owner nor a Space administrator."""


class TodoBotScopeError(Forbidden):
    """The selected Bot is not eligible for the Todo's Space."""


class TodoBotAmbiguousError(Conflict):
    """More than one eligible live Bot shares the selected Bot id."""


class TodoExecutionAuthError(Unauthorized):
    """The Bot execution credential is missing, stale, or mismatched."""


class TodoArtifactNotFoundError(NotFound):
    """The requested Todo artifact does not exist under the addressed Todo."""


class TodoArtifactContentError(ValidationError):
    """A reported artifact does not satisfy its kind-specific contract."""


class TodoArtifactUploadTooLargeError(ValidationError):
    """An uploaded file exceeds the shared artifact storage limit."""


class TodoArtifactObjectNotFoundError(NotFound):
    """The artifact row exists but its object bytes are missing."""


class TodoArtifactStorageNotConfiguredError(InternalError):
    """No deployment object-storage plugin is available for Todo files."""


class TodoArtifactStorageError(InternalError):
    """The configured object store failed an operation."""


class TodoSourceAuthError(Unauthorized):
    """The Human request cannot obtain a usable source credential."""


class TodoSourceUnavailableError(InternalError):
    """The configured source service or MCP endpoint is unavailable."""


class TodoSourceResponseError(InternalError):
    """The source returned a response that cannot be normalized safely."""


class TodoSourceWorkItemNotFoundError(NotFound):
    """The selected source work item is absent or no longer visible."""


class TodoSourceAlreadyImportedError(Conflict):
    """The external work item already belongs to a Todo in this Space."""

    def __init__(self, existing_todo_id: str) -> None:
        super().__init__("Dima work item already imported")
        self.existing_todo_id = existing_todo_id


class TodoAutoImportRuleNotFoundError(NotFound):
    """The automatic Dima import rule is outside the caller's scope."""


class TodoAutoImportRuleDisabledError(Conflict):
    """A disabled automatic import rule cannot create new Todos."""


class TodoAutoImportCursorConflictError(Conflict):
    """An Agent attempted to move an import cursor backwards."""


class TodoTemplateValidationError(ValidationError):
    """A Todo template definition violates the supported product contract."""


class TodoTemplateNotFoundError(NotFound):
    """The requested Todo template or version is outside the current scope."""


class TodoTemplateStateConflictError(Conflict):
    """The requested Todo template mutation is illegal in its current state."""


class TodoBotTeamEditForbiddenError(Forbidden):
    """Only the Bot team creator may update that Bot team."""

    def __init__(self, detail: str = "Only creator may edit Bot team") -> None:
        super().__init__(detail)


class TodoBotTeamArchiveForbiddenError(Forbidden):
    """Only the Bot team creator may archive that Bot team."""

    def __init__(self, detail: str = "Only creator may archive Bot team") -> None:
        super().__init__(detail)


class TodoBotTeamAutoImportUseError(Conflict):
    """An enabled automatic Dima import rule still selects this Bot team."""

    def __init__(
        self, detail: str = "Bot team is used by enabled auto import"
    ) -> None:
        super().__init__(detail)


class TodoProductInteractionInFlightError(Conflict):
    """One interaction is already sending or awaiting a delivery decision."""

    def __init__(self, interaction_id: str) -> None:
        super().__init__("A Product interaction is already in flight")
        self.interaction_id = interaction_id


class TodoProductInteractionNotCancellableError(Conflict):
    """A completed or cancelled interaction cannot receive a stop request."""

    def __init__(self, state: str) -> None:
        super().__init__("Product interaction cannot be cancelled")
        self.state = state


class TodoProductInteractionTransitionError(Conflict):
    """A local Product interaction cannot move to the requested state."""

    def __init__(self, current: str, new: str) -> None:
        super().__init__("Product interaction state transition is not allowed")
        self.current = current
        self.new = new


class TodoProductInteractionTerminalTodoError(Conflict):
    """Terminal Todos cannot open or continue Product interactions."""

    def __init__(self, status: str) -> None:
        super().__init__("Terminal Todo cannot receive Product interactions")
        self.status = status


class TodoProductRuntimeNotReadyError(Conflict):
    """A Product Todo has no runtime Collet yet and cannot interact."""

    # ``DomainError.__init__`` requires ``detail`` positionally, so a bare
    # ``raise TodoProductRuntimeNotReadyError()`` produced a TypeError that
    # escaped the 409 mapping as a 500 (online 2026-12-02). The default keeps
    # every raise site — current and future — inside the published contract.
    def __init__(self, detail: str = "Todo product runtime is not ready") -> None:
        super().__init__(detail)


class TodoProductInvalidRuntimeBindingError(Conflict):
    """The Todo's Product and Context runtime bindings conflict."""

    # Same construction bug class as TodoProductRuntimeNotReadyError above.
    def __init__(self, detail: str = "Todo runtime binding is invalid") -> None:
        super().__init__(detail)


class TodoProductRuntimeUnavailableError(InternalError):
    """The Product runtime could not prepare this Todo for execution."""


class TodoProductRuntimeStopError(InternalError):
    """The Product runtime could not be asked to stop this Todo's execution."""
