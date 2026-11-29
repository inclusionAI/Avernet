"""Registered real-service progress delivery using normal user authentication."""

from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)
from tests.community.endpoints.product_progress_seeds import (
    seed_running_stage,
    REPORT,
)

PATH = "/api/v1/collaboration/task/context_collab/events"
AUTH = {"x-user-id": "u1"}


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="happy",
    seed=seed_running_stage,
    input=CaseInput(headers=AUTH, json_body=REPORT),
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"accepted": True, "type": "RUN_FAILED", "revision": 3}},
    ),
)
def report_event_happy():
    """The authenticated product owner can report a failure without a Bot signature."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="invalid_attempt",
    seed=seed_running_stage,
    input=CaseInput(headers=AUTH, json_body={**REPORT, "attempt": "forged"}),
    expect=ExpectError(status=409),
)
def report_event_invalid_attempt():
    """Authenticated does not mean allocated; the stored attempt fence remains mandatory."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="unauthenticated",
    seed=seed_running_stage,
    input=CaseInput(json_body=REPORT),
    expect=ExpectError(status=401),
)
def report_event_unauthenticated():
    """Normal internal user authentication is still required."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="wrong_owner",
    seed=seed_running_stage,
    input=CaseInput(headers={"x-user-id": "another-owner"}, json_body=REPORT),
    expect=ExpectError(status=403),
)
def report_event_wrong_owner():
    """An unrelated authenticated user cannot report another owner's stage."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="removed_revision",
    seed=seed_running_stage,
    input=CaseInput(headers=AUTH, json_body={**REPORT, "expected_revision": 2}),
    expect=ExpectError(status=422),
)
def report_event_removed_revision():
    """Revision is server-owned, not an accepted caller field."""
