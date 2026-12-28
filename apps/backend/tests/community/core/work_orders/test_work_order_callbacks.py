"""Unit tests for opt-in work-order decision callbacks."""

import json
from collections.abc import Callable
from datetime import datetime
from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.work_orders.callbacks import (
    FriendDecisionCallbackHandler,
    WorkOrderCallbackCredential,
    WorkOrderDecisionCallbackDispatcher,
    friend_request_id,
    validate_friend_approval_event,
)
from agentclaw.community.core.work_orders.errors import (
    WorkOrderCallbackError,
    WorkOrderFriendApplicantRemovedError,
    WorkOrderFriendRequestTerminalError,
    WorkOrderInvalidEventError,
)
from agentclaw.community.core.work_orders.models import (
    WorkOrderApprovalContext,
    WorkOrderApproverRecord,
    WorkOrderApproverStatus,
    WorkOrderBizType,
    WorkOrderDecision,
    WorkOrderEventType,
    WorkOrderRecord,
    WorkOrderStatus,
)
from agentclaw.community.plugin_api.http_client import HttpClient


NOW = datetime(2026, 8, 27, 10, 0, 0)

# What the re-signer hands back. A sentinel rather than a real JWT: this suite
# asserts that the *re-addressed* credential is what reaches BCN and that the
# inbound one is what reaches the re-signer — whether the copy satisfies BCN's
# contract is ``core/gateway_principal``'s question, and ``test_signer.py``
# answers it against that contract directly.
READDRESSED_PRINCIPAL = "readdressed-principal-token"


class StubResigner:
    """Stands in for ``resign_principal_for_bcn``, recording what it was given."""

    def __init__(self, readdressed: str = READDRESSED_PRINCIPAL) -> None:
        self._readdressed = readdressed
        self.calls: list[str] = []

    def __call__(self, token: str) -> str:
        self.calls.append(token)
        return self._readdressed


class FailingResigner:
    """A re-signer that refuses, as it does for a token that does not verify."""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error or ValueError("principal token rejected")

    def __call__(self, token: str) -> str:
        raise self._error


def _handler(
    http: HttpClient,
    *,
    resign: Callable[[str], str] | None = None,
    timeout: float = 10.0,
) -> FriendDecisionCallbackHandler:
    """Build the handler under test with a re-signer that is never a no-op."""
    return FriendDecisionCallbackHandler(
        http, resign_principal=resign or StubResigner(), timeout=timeout
    )


def _context(
    *,
    event_type: WorkOrderEventType = WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED,
    biz_type: str = WorkOrderBizType.BOT_FRIEND.value,
    biz_data: str | None = json.dumps({"request_ids": ["request/77"]}),
) -> WorkOrderApprovalContext:
    order = WorkOrderRecord(
        id=11,
        work_order_no="WO-11",
        biz_type=biz_type,
        biz_id="legacy-id",
        biz_data=biz_data,
        applicant_user_id="applicant-1",
        apply_reason=None,
        status=WorkOrderStatus.PENDING,
        reviewer_user_id=None,
        review_remark=None,
        reviewed_at=None,
        env="dev",
        gmt_created=NOW,
        gmt_modified=NOW,
    )
    return WorkOrderApprovalContext(
        work_order=order,
        approver=WorkOrderApproverRecord(
            id=21,
            work_order_id=11,
            approver_user_id="reviewer-1",
            status=WorkOrderApproverStatus.PENDING,
            review_remark=None,
            reviewed_at=None,
            env="dev",
            gmt_created=NOW,
            gmt_modified=NOW,
        ),
        source_event_type=event_type.value,
    )


def _response(payload: object, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=payload,
        request=httpx.Request("POST", "https://bcn.test/callback"),
    )


def test_friend_handler_readdresses_the_principal_and_forwards_the_rest() -> None:
    """BCN is called with the re-addressed credential, and nothing else changes.

    The inbound ``X-Avernet-Principal`` is addressed to ``backend`` and BCN
    refuses it, so relaying it verbatim — as this handler used to — failed every
    friend approval on BCN's audience check. Every other supplied header is
    still forwarded untouched: this seam forwards a credential, it does not
    compose a request.
    """
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response({"success": True, "data": {}})
    resigner = StubResigner()
    handler = _handler(http, resign=resigner, timeout=3.0)
    credential = WorkOrderCallbackCredential(
        headers={
            "Authorization": "Bearer token",
            "X-Avernet-Principal": "principal-token",
            "X-Trace-Id": "trace",
        }
    )

    handler.handle(
        context=_context(),
        decision=WorkOrderDecision.APPROVED,
        review_remark=None,
        credential=credential,
    )

    assert resigner.calls == ["principal-token"]
    http.post.assert_called_once_with(
        "/openapi/v1/collaboration/friend-connections/requests/request%2F77/accept",
        json=None,
        headers={
            "Authorization": "Bearer token",
            "X-Avernet-Principal": READDRESSED_PRINCIPAL,
            "X-Trace-Id": "trace",
        },
        timeout=3.0,
    )
    assert credential.headers["X-Avernet-Principal"] == "principal-token"


def test_friend_handler_readdresses_a_lowercased_principal_header() -> None:
    """Header names are case-insensitive; the inbound spelling is not ours to pick."""
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response({"success": True})
    resigner = StubResigner()
    handler = _handler(http, resign=resigner)

    handler.handle(
        context=_context(),
        decision=WorkOrderDecision.APPROVED,
        review_remark=None,
        credential=WorkOrderCallbackCredential(
            headers={"x-avernet-principal": "principal-token"}
        ),
    )

    assert resigner.calls == ["principal-token"]
    assert http.post.call_args.kwargs["headers"] == {
        "x-avernet-principal": READDRESSED_PRINCIPAL
    }


def test_friend_handler_leaves_a_credential_without_a_principal_alone() -> None:
    """Nothing to re-address, so nothing is invented — the call fails at BCN.

    Which is the same outcome as before this change, with the existing
    ``has_principal=False`` diagnostic already naming why.
    """
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response({"success": True})
    resigner = StubResigner()
    handler = _handler(http, resign=resigner)

    handler.handle(
        context=_context(),
        decision=WorkOrderDecision.APPROVED,
        review_remark=None,
        credential=WorkOrderCallbackCredential(
            headers={"Authorization": "Bearer token", "X-Avernet-Principal": "  "}
        ),
    )

    assert resigner.calls == []
    assert http.post.call_args.kwargs["headers"] == {
        "Authorization": "Bearer token",
        "X-Avernet-Principal": "  ",
    }


def test_friend_handler_fails_closed_when_the_principal_cannot_be_readdressed(
    caplog,
) -> None:
    """No credential BCN would accept means no call and no stored decision.

    A token that does not verify, or a deployment with no signing key, both land
    here. Sending the original anyway would only trade this failure for a 403
    from BCN, and the approval must not be persisted either way.
    """
    caplog.set_level("INFO", logger="start")
    http = MagicMock(spec=HttpClient)
    handler = _handler(http, resign=FailingResigner())

    with pytest.raises(WorkOrderCallbackError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(
                headers={"X-Avernet-Principal": "secret-principal"}
            ),
        )

    http.post.assert_not_called()
    failure_log = next(
        record
        for record in caplog.records
        if record.message.startswith(
            "friend work-order BCN callback credential could not be re-addressed:"
        )
    )
    assert "exception_type=ValueError" in failure_log.message
    assert "secret-principal" not in caplog.text


def test_friend_handler_logs_bcn_response_details_without_credentials(caplog) -> None:
    caplog.set_level("INFO", logger="start")
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {
            "code": 403201,
            "message": "Forbidden",
            "data": None,
            "request_id": "bcn-request-1",
        },
        status_code=403,
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderCallbackError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(
                headers={
                    "Authorization": "Bearer secret-auth",
                    "X-Avernet-Principal": "secret-principal",
                }
            ),
        )

    request_log = next(
        record
        for record in caplog.records
        if record.message == "friend work-order BCN callback request"
    )
    response_log = next(
        record
        for record in caplog.records
        if record.message == "friend work-order BCN callback response"
    )
    assert not hasattr(request_log, "request_body")
    assert request_log.has_authorization is True
    assert request_log.has_x_avernet_principal is True
    auth_log = next(
        record
        for record in caplog.records
        if record.message == "BCN callback auth headers"
    )
    assert auth_log.has_principal is True
    assert auth_log.principal_header_count == 1
    assert auth_log.principal_length == len(READDRESSED_PRINCIPAL)
    assert auth_log.has_authorization is True
    assert len(auth_log.principal_fingerprint) == 16
    assert len(auth_log.source_principal_fingerprint) == 16
    assert request_log.principal_header_count == 1
    # The credential BCN was actually handed, not the one that arrived: after
    # re-addressing they are different tokens, so both digests are logged and
    # the hop stays correlatable across the two components' log lines.
    assert request_log.principal_length == len(READDRESSED_PRINCIPAL)
    assert len(request_log.principal_fingerprint) == 16
    assert len(request_log.source_principal_fingerprint) == 16
    assert request_log.source_principal_fingerprint != request_log.principal_fingerprint
    assert "secret-principal" not in request_log.message
    assert response_log.http_status == 403
    assert response_log.response_code == 403201
    assert not hasattr(response_log, "response_message")
    assert response_log.response_request_id == "bcn-request-1"
    assert not hasattr(response_log, "response_body_raw")
    assert response_log.response_body_length > 0
    assert response_log.duration_ms >= 0
    assert "secret-auth" not in caplog.text
    assert "secret-principal" not in caplog.text


def test_friend_handler_accepts_openapi_success_envelope() -> None:
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {
            "code": 20_000,
            "message": "OK",
            "data": {"request_id": "request/77"},
            "request_id": "bcn-request-1",
        }
    )
    handler = _handler(http)

    handler.handle(
        context=_context(),
        decision=WorkOrderDecision.APPROVED,
        review_remark=None,
        credential=WorkOrderCallbackCredential(
            headers={"x-avernet-principal": "principal-token"}
        ),
    )


def test_friend_handler_classifies_terminal_friend_request_conflict() -> None:
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {
            "code": 40_900,
            "message": "cannot accept a rejected friend request",
            "data": {"error_code": "conflict"},
        },
        status_code=409,
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderFriendRequestTerminalError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )


def test_friend_handler_classifies_removed_applicant_as_business_hint() -> None:
    """Deleting the requesting bot before approval yields an actionable 409.

    Previously every BCN business refusal collapsed into the generic
    ``WorkOrderCallbackError``, so the reviewing side saw an opaque upstream
    failure instead of the actual condition. BCN's business code for the
    deleted-sender refusal is positively classified; the work order is left
    untouched and every other failure keeps the generic semantics.
    """
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {
            "code": 99_011_004,
            "message": "applicant bot no longer exists",
            "data": {"error_code": "applicant_removed"},
        },
        status_code=200,
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderFriendApplicantRemovedError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )


def test_friend_handler_classifies_removed_applicant_on_reject_decision() -> None:
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {
            "code": 99_011_004,
            "message": "applicant bot no longer exists",
            "data": {"error_code": "applicant_removed"},
        },
        status_code=409,
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderFriendApplicantRemovedError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.REJECTED,
            review_remark="not needed anymore",
            credential=WorkOrderCallbackCredential(headers={}),
        )


def test_friend_handler_keeps_generic_failure_for_unknown_bcn_code() -> None:
    """An unregistered BCN business code must not raise the removed-sender error.

    Fail-closed counterexample: the classification is whitelist-positive on
    the observed code; anything else — including codes that look adjacent —
    keeps the generic upstream-callback failure so unknown semantics can
    never masquerade as a friendly outcome.
    """
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {
            "code": 99_011_099,
            "message": "some other business refusal",
            "data": {"error_code": "mystery"},
        },
        status_code=200,
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderCallbackError) as excinfo:
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )

    assert not isinstance(excinfo.value, WorkOrderFriendApplicantRemovedError)


def test_removed_applicant_error_maps_to_envelope_hint() -> None:
    """The OpenAPI layer publishes the condition, not a generic 502."""
    from agentclaw.community.adapters.http.openapi_v1.errors_work_order import (
        WORK_ORDER_ERROR_CODES,
        WORK_ORDER_ERROR_STATUS,
        WorkOrderErrorCode,
        WorkOrderPublicErrorMessage,
    )

    status_message = WORK_ORDER_ERROR_STATUS[WorkOrderFriendApplicantRemovedError]
    assert status_message == (
        409,
        WorkOrderPublicErrorMessage.FRIEND_APPLICANT_REMOVED,
    )
    assert WORK_ORDER_ERROR_CODES[WorkOrderFriendApplicantRemovedError] == (
        WorkOrderErrorCode.FRIEND_APPLICANT_REMOVED
    )
    assert WorkOrderErrorCode.FRIEND_APPLICANT_REMOVED == 409_210
    assert WorkOrderPublicErrorMessage.FRIEND_APPLICANT_REMOVED == (
        "The friend request sender is no longer available; "
        "the request cannot be completed. Please refresh the list."
    )
    # The generic callback failure keeps its own envelope semantics.
    assert WORK_ORDER_ERROR_STATUS[WorkOrderCallbackError][0] == 502


def test_friend_handler_logs_non_json_bcn_response(caplog) -> None:
    caplog.set_level("INFO", logger="start")
    http = MagicMock(spec=HttpClient)
    http.post.return_value = httpx.Response(
        502,
        text="Bad Gateway",
        request=httpx.Request("POST", "https://bcn.test/callback"),
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderCallbackError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )

    response_log = next(
        record
        for record in caplog.records
        if record.message == "friend work-order BCN callback response"
    )
    assert response_log.http_status == 502
    assert response_log.response_code is None
    assert response_log.response_body_length == len("Bad Gateway")
    assert not hasattr(response_log, "response_body_raw")
    failure_log = next(
        record
        for record in caplog.records
        if record.message == "friend work-order decision callback failed"
    )
    assert failure_log.exception_type == "HTTPStatusError"
    assert failure_log.response_body_length == len("Bad Gateway")
    assert not hasattr(failure_log, "response_body_raw")
    assert failure_log.principal_header_count == 0
    assert failure_log.principal_fingerprint is None
    assert failure_log.source_principal_fingerprint is None
    assert failure_log.principal_length is None


def test_friend_handler_omits_large_response_body_from_logs(caplog) -> None:
    caplog.set_level("INFO", logger="start")
    http = MagicMock(spec=HttpClient)
    large_body = "x" * 16_385
    http.post.return_value = httpx.Response(
        502,
        text=large_body,
        request=httpx.Request("POST", "https://bcn.test/callback"),
    )
    handler = _handler(http)

    with pytest.raises(WorkOrderCallbackError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )

    response_log = next(
        record
        for record in caplog.records
        if record.message == "friend work-order BCN callback response"
    )
    assert not hasattr(response_log, "response_body_raw")
    assert response_log.response_body_length == len(large_body)
    assert large_body not in caplog.text


def test_friend_handler_rejects_with_review_reason() -> None:
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response({"success": True})
    handler = _handler(http)

    handler.handle(
        context=_context(event_type=WorkOrderEventType.BOT2BOT_FRIEND_APPLIED),
        decision=WorkOrderDecision.REJECTED,
        review_remark="not allowed",
        credential=WorkOrderCallbackCredential(headers={}),
    )

    assert http.post.call_args.kwargs["json"] == {"reason": "not allowed"}
    assert http.post.call_args.args[0].endswith("/reject")


@pytest.mark.parametrize(
    "response",
    [
        _response({"success": False}),
        _response({"data": {}}, status_code=200),
        _response({"success": True}, status_code=500),
    ],
)
def test_friend_handler_turns_every_upstream_failure_into_callback_error(
    response: httpx.Response,
) -> None:
    http = MagicMock(spec=HttpClient)
    http.post.return_value = response
    handler = _handler(http)

    with pytest.raises(WorkOrderCallbackError):
        handler.handle(
            context=_context(),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )


def test_friend_handler_rejects_wrong_biz_type_before_http() -> None:
    http = MagicMock(spec=HttpClient)
    handler = _handler(http)

    with pytest.raises(WorkOrderInvalidEventError, match="BOT_FRIEND"):
        handler.handle(
            context=_context(biz_type="OTHER"),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )

    http.post.assert_not_called()


@pytest.mark.parametrize("biz_data", [None, "not-json", "[]"])
def test_friend_handler_rejects_invalid_persisted_json(biz_data: str | None) -> None:
    http = MagicMock(spec=HttpClient)
    handler = _handler(http)

    with pytest.raises(WorkOrderInvalidEventError):
        handler.handle(
            context=_context(biz_data=biz_data),
            decision=WorkOrderDecision.APPROVED,
            review_remark=None,
            credential=WorkOrderCallbackCredential(headers={}),
        )

    http.post.assert_not_called()


def test_dispatcher_is_noop_for_unregistered_event() -> None:
    http = MagicMock(spec=HttpClient)
    dispatcher = WorkOrderDecisionCallbackDispatcher(
        http, resign_principal=StubResigner()
    )
    context = _context().model_copy(update={"source_event_type": "OTHER_APPLIED"})

    assert dispatcher.requires_callback(context.source_event_type) is False
    dispatcher.dispatch(
        context=context,
        decision=WorkOrderDecision.APPROVED,
        review_remark=None,
        credential=WorkOrderCallbackCredential(headers={}),
    )

    http.post.assert_not_called()


def test_dispatcher_registers_both_friend_events() -> None:
    dispatcher = WorkOrderDecisionCallbackDispatcher(
        MagicMock(spec=HttpClient), resign_principal=StubResigner()
    )

    assert dispatcher.requires_callback(
        WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED.value
    )
    assert dispatcher.requires_callback(WorkOrderEventType.BOT2BOT_FRIEND_APPLIED.value)


def test_dispatcher_invokes_registered_friend_handler() -> None:
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response({"success": True})
    dispatcher = WorkOrderDecisionCallbackDispatcher(
        http, resign_principal=StubResigner()
    )

    dispatcher.dispatch(
        context=_context(),
        decision=WorkOrderDecision.APPROVED,
        review_remark=None,
        credential=WorkOrderCallbackCredential(headers={}),
    )

    http.post.assert_called_once()


def test_creation_validation_ignores_non_friend_events() -> None:
    validate_friend_approval_event(
        biz_type="SKILL_COLLABORATOR",
        event_type=WorkOrderEventType.SKILL_COLLABORATOR_APPLIED.value,
        biz_data=None,
    )
    validate_friend_approval_event(
        biz_type="ANY",
        event_type="UNKNOWN",
        biz_data=None,
    )


def test_creation_validation_rejects_friend_event_with_wrong_biz_type() -> None:
    with pytest.raises(WorkOrderInvalidEventError, match="BOT_FRIEND"):
        validate_friend_approval_event(
            biz_type="OTHER",
            event_type=WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED.value,
            biz_data={"request_ids": ["request-1"]},
        )


def test_creation_validation_accepts_friend_contract_and_trims_id() -> None:
    biz_data = {"request_ids": [" request-1 "]}

    validate_friend_approval_event(
        biz_type=WorkOrderBizType.BOT_FRIEND.value,
        event_type=WorkOrderEventType.HUMAN2BOT_FRIEND_APPLIED.value,
        biz_data=biz_data,
    )

    assert friend_request_id(biz_data) == "request-1"


def test_callback_diagnostics_omit_echoed_secrets_and_review_reason(caplog):
    caplog.set_level("INFO", logger="start")
    http = MagicMock(spec=HttpClient)
    http.post.return_value = _response(
        {"code": 403201, "message": "echo-private-body", "data": "echo-private-body"},
        status_code=403,
    )
    with pytest.raises(WorkOrderCallbackError):
        _handler(http).handle(
            context=_context(),
            decision=WorkOrderDecision.REJECTED,
            review_remark="private-review-reason",
            credential=WorkOrderCallbackCredential(headers={}),
        )
    diagnostic_records = repr([record.__dict__ for record in caplog.records])
    assert "echo-private-body" not in diagnostic_records
    assert "private-review-reason" not in diagnostic_records
