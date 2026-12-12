"""Liveness is a probe, maintained outside business-journey coverage."""

from tests.community.framework import CaseInput, ExpectSuccess, endpoint_test


@endpoint_test(
    method="GET",
    path="/api/health",
    scenario="http_liveness",
    input=CaseInput(),
    expect=ExpectSuccess(status=200),
)
def test_liveness(): ...
