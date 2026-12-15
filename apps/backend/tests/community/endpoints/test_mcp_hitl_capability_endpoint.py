"""Endpoint-framework coverage for the HITL capability surface.

``GET /api/mcp/hitl-capability`` is the machine-readable verdict that keeps a
same-named third-party MCP from being advertised as native engine support. The
gate requires a happy and an error case for every live route; a missing
``engine_type`` is the endpoint's only request-level rejection.
"""

from __future__ import annotations

from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_PATH = "/api/mcp/hitl-capability"
_HEADERS = {"x-user-id": "u_hitl_capability"}


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="native_engine",
    input=CaseInput(
        headers=_HEADERS,
        query_params={"engine_type": "hermes"},
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "engine_type": "hermes",
            "supported": True,
            "status": "native",
            "tool_name": "hitl_request",
            "server_code": "hitl",
            "guidance": None,
        },
    ),
)
def hitl_capability_native_engine():
    """A native engine resolves to the registry-based supported verdict."""


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="missing_engine_type",
    input=CaseInput(headers=_HEADERS),
    expect=ExpectError(status=422),
)
def hitl_capability_requires_engine_type():
    """The verdict is engine-scoped, so a missing engine type is rejected."""
