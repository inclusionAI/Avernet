"""Stable public error mapping for the Todo workbench."""

from agentclaw.community.core.task.todos.collaboration.protocol import (
    TodoCollaborationError,
)
from agentclaw.community.core.task.todos.errors import (
    TodoArtifactContentError,
    TodoArtifactNotFoundError,
    TodoArtifactObjectNotFoundError,
    TodoArtifactStorageError,
    TodoArtifactStorageNotConfiguredError,
    TodoArtifactUploadTooLargeError,
    TodoAutoImportCursorConflictError,
    TodoAutoImportRuleDisabledError,
    TodoAutoImportRuleNotFoundError,
    TodoBotAmbiguousError,
    TodoBotTeamArchiveForbiddenError,
    TodoBotTeamAutoImportUseError,
    TodoBotTeamEditForbiddenError,
    TodoBotScopeError,
    TodoCancelForbiddenError,
    TodoExecutionAuthError,
    TodoNotFoundError,
    TodoProductInteractionInFlightError,
    TodoProductInteractionNotCancellableError,
    TodoProductInteractionTransitionError,
    TodoProductInteractionTerminalTodoError,
    TodoProductInvalidRuntimeBindingError,
    TodoProductRuntimeStopError,
    TodoProductRuntimeNotReadyError,
    TodoSourceAlreadyImportedError,
    TodoSourceAuthError,
    TodoSourceResponseError,
    TodoSourceUnavailableError,
    TodoSourceWorkItemNotFoundError,
    TodoStateConflictError,
)

TODO_HTTP_ERRORS: dict[type[Exception], tuple[int, str]] = {
    TodoNotFoundError: (404, "Not found"),
    TodoStateConflictError: (409, "Todo state conflict"),
    TodoProductInteractionInFlightError: (409, "Product interaction is in flight"),
    TodoProductInteractionNotCancellableError: (409, "Product interaction cannot be cancelled"),
    TodoProductInteractionTransitionError: (409, "Product interaction transition conflict"),
    TodoProductInteractionTerminalTodoError: (409, "Todo is terminal"),
    TodoProductInvalidRuntimeBindingError: (409, "Todo runtime binding is invalid"),
    TodoProductRuntimeNotReadyError: (409, "Todo product runtime is not ready"),
    TodoProductRuntimeStopError: (502, "Todo product runtime stop failed"),
    TodoBotScopeError: (403, "Forbidden"),
    TodoCancelForbiddenError: (403, "Forbidden"),
    TodoBotTeamArchiveForbiddenError: (
        403, "Only the Bot team creator may archive it"
    ),
    TodoBotTeamAutoImportUseError: (
        409, "An enabled auto-import rule still uses this Bot team"
    ),
    TodoBotTeamEditForbiddenError: (
        403, "Only the Bot team creator may edit it"
    ),
    TodoBotAmbiguousError: (409, "Todo bot is ambiguous"),
    TodoExecutionAuthError: (401, "Invalid Todo execution credential"),
    TodoArtifactNotFoundError: (404, "Not found"),
    TodoArtifactContentError: (422, "Invalid Todo artifact"),
    TodoArtifactUploadTooLargeError: (413, "Todo artifact is too large"),
    TodoArtifactObjectNotFoundError: (404, "Not found"),
    TodoArtifactStorageNotConfiguredError: (503, "Todo artifact storage unavailable"),
    TodoArtifactStorageError: (502, "Todo artifact storage operation failed"),
    TodoAutoImportRuleNotFoundError: (404, "Not found"),
    TodoAutoImportRuleDisabledError: (409, "Todo auto-import rule is disabled"),
    TodoAutoImportCursorConflictError: (409, "Todo auto-import cursor conflict"),
    TodoCollaborationError: (503, "Todo collaboration service unavailable"),
    TodoSourceAuthError: (401, "Dima authorization is unavailable"),
    TodoSourceAlreadyImportedError: (409, "Dima work item already imported"),
    TodoSourceUnavailableError: (503, "Dima source is unavailable"),
    TodoSourceResponseError: (502, "Dima source returned an invalid response"),
    TodoSourceWorkItemNotFoundError: (404, "Not found"),
}

__all__ = ["TODO_HTTP_ERRORS"]
