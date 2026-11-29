"""Registered signed product-event alias retains the existing progress contract."""

from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)
from tests.community.endpoints.product_progress_seeds import (
    seed_running_stage,
    signed_headers,
    REPORT,
)

PATH = "/api/v1/collaboration/task/context_collab/events"


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="happy",
    seed=seed_running_stage,
    input=CaseInput(headers=signed_headers(), json_body=REPORT),
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"accepted": True, "type": "RUN_FAILED", "revision": 3}},
    ),
)
def report_event_happy():
    """The alias delegates a signed event to the actual rollout engine."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="invalid_attempt",
    seed=seed_running_stage,
    input=CaseInput(
        headers=signed_headers(), json_body={**REPORT, "attempt": "forged"}
    ),
    expect=ExpectError(status=409),
)
def report_event_invalid_attempt():
    """An authenticated but unallocated report cannot update the aggregate."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="unsigned",
    seed=seed_running_stage,
    input=CaseInput(headers={"x-user-id": "u1"}, json_body=REPORT),
    expect=ExpectError(status=401),
)
def report_event_unsigned():
    """The new route does not turn human authentication into Bot authority."""
