"""Leaf failures exposed by the work-order Service API."""


class WorkOrderError(RuntimeError):
    """Base class for work-order failures."""


class WorkOrderNotFoundError(WorkOrderError):
    pass


class WorkOrderNotificationNotFoundError(WorkOrderError):
    pass


class WorkOrderAccessDeniedError(WorkOrderError):
    pass


class WorkOrderInvalidReasonError(WorkOrderError):
    pass


class WorkOrderInvalidRemarkError(WorkOrderError):
    pass


class WorkOrderAlreadyPendingError(WorkOrderError):
    pass


class WorkOrderAlreadyProcessedError(WorkOrderError):
    pass


class WorkOrderApplicantAlreadyMemberError(WorkOrderError):
    pass


class WorkOrderApplicantAlreadyEditorError(WorkOrderError):
    pass


class WorkOrderJoinNotAllowedError(WorkOrderError):
    pass


class WorkOrderBotEditorRequestNotAllowedError(WorkOrderError):
    pass


class WorkOrderSkillEditorRequestNotAllowedError(WorkOrderError):
    pass


class WorkOrderSkillApplicantAlreadyEditorError(WorkOrderError):
    pass


class WorkOrderNoReviewerError(WorkOrderError):
    pass


class WorkOrderInvalidEventError(WorkOrderError):
    pass


class WorkOrderCallbackError(WorkOrderError):
    """A required upstream business callback failed or reported failure."""

    pass


class WorkOrderFriendRequestTerminalError(WorkOrderError):
    """BCN reports that the friend request can no longer be reviewed."""

    pass


class WorkOrderFriendApplicantRemovedError(WorkOrderError):
    """BCN reports that the friend request's sender no longer exists.

    Observed on the pre-production environment when a friend-connection request
    is accepted or rejected after the requesting bot has been deleted: BCN
    answers with its business code ``99011004`` instead of a success envelope.
    Unlike the terminal conflict this is not treated as a state transition —
    the work order stays pending — but the surfaced message must say what
    happened instead of the generic upstream-callback failure.
    """

    pass


class WorkOrderLocalFinalizeError(WorkOrderError):
    """Remote decision confirmed, local persistence failed or outcome is uncertain."""

    def __init__(self, work_order_id: int) -> None:
        self.work_order_id = work_order_id
        super().__init__(
            "External decision completed; local result persistence failed. "
            "Reconcile before retrying."
        )
