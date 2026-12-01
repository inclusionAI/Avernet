"""Registered happy and authorization cases for the manual sandbox probe."""

from typing import Annotated

import httpx

from agentclaw.community.kernel.device_dto import ProxyRequest
from agentclaw.community.plugin_api.http_client import QUALIFIER_GENERAL, HttpClient
from agentclaw.community.plugin_api.sandbox_runtime import SandboxRuntimeClient
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.access import make_staff_user
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_method,
    endpoint_test,
)

_PATH = "/api/system/health/sandbox-instance"
_SANDBOX = "ARCA-SANDBOX-11111111-2222-3333-4444-555555555555@2"
_ENV = get_current_env()
_ADMIN = "100000"  # admin.super_admin in the test configuration
_USER = "sandbox-probe-user"
_QUERY = {"sandbox_id": _SANDBOX, "env": _ENV}


def _seed_probe(world):
    make_staff_user(world, user_id=_ADMIN)

    def build_proxy_request(_runtime, *, sandbox_id, api_path, port):
        assert (sandbox_id, api_path, port) == (_SANDBOX, "/api/engine/status", 20003)
        return ProxyRequest(url="https://runtime.test/api/engine/status", headers={})

    bind_method(world, SandboxRuntimeClient, "build_proxy_request", build_proxy_request)
    world.get(Annotated[HttpClient, QUALIFIER_GENERAL]).set_response(
        "get",
        httpx.Response(
            200,
            json={"engine": "openclaw", "transition": None, "process": {"running": True}},
        ),
    )


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="super_admin_reads_exact_sandbox_health",
    input=CaseInput(query_params=_QUERY, headers={"x-user-id": _ADMIN}),
    seed=_seed_probe,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "sandbox_id": _SANDBOX,
            "env": _ENV,
            "engine": {"engine": "openclaw", "state": "ready", "reason": "openclaw_probe_passed"},
        },
    ),
)
def super_admin_reads_exact_sandbox_health():
    """The diagnostic route reads existing runtime status through the real service."""


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="forbidden_for_non_super_admin",
    input=CaseInput(query_params=_QUERY, headers={"x-user-id": _USER}),
    seed=lambda world: make_staff_user(world, user_id=_USER),
    expect=ExpectError(status=403),
)
def forbidden_for_non_super_admin():
    """An authenticated non-admin cannot probe an arbitrary sandbox over HTTP."""
