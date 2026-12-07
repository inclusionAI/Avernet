"""Registered real-service trusted internal progress delivery."""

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
@endpoint_test(
    method="POST",
    path=PATH,
    scenario="happy",
    seed=seed_running_stage,
    input=CaseInput(json_body=REPORT),
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"accepted": True, "type": "RUN_FAILED", "revision": 3}},
    ),
)
def report_event_happy():
    """Trusted internal runtime can report a failure without a user login."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="removed_attempt",
    seed=seed_running_stage,
    input=CaseInput(json_body={**REPORT, "attempt": "forged"}),
    expect=ExpectError(status=422),
)
def report_event_removed_attempt():
    """Execution attempt is server-owned, not an accepted caller field."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="no-user-identity",
    seed=seed_running_stage,
    input=CaseInput(json_body=REPORT),
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"accepted": True, "type": "RUN_FAILED", "revision": 3}},
    ),
)
def report_event_no_user_identity():
    """The deployment-trusted ingress does not require user identity."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="client_identity_headers_are_ignored",
    seed=seed_running_stage,
    input=CaseInput(headers={"x-user-id": "another-owner"}, json_body=REPORT),
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"accepted": True, "type": "RUN_FAILED", "revision": 3}},
    ),
)
def report_event_client_identity_headers_are_ignored():
    """The server derives the report actor instead of trusting headers."""


@endpoint_test(
    method="POST",
    path=PATH,
    scenario="removed_revision",
    seed=seed_running_stage,
    input=CaseInput(json_body={**REPORT, "expected_revision": 2}),
    expect=ExpectError(status=422),
)
def report_event_removed_revision():
    """Revision is server-owned, not an accepted caller field."""
