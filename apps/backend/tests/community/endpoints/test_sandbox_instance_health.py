"""Registered happy and authorization cases for the manual sandbox probe."""

import json

from agentclaw.community.kernel.device_dto import CommandResult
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

    def exec_command(_runtime, *, sandbox_id, tenant_idx, cmd, timeout_ms):
        assert sandbox_id == _SANDBOX.rsplit("@", 1)[0]
        assert tenant_idx == 2
        assert timeout_ms == 10_000
        assert cmd == (
            "curl --silent --show-error --noproxy '*' --max-time 5 "
            "--write-out '\\n%{http_code}' 'http://127.0.0.1:20003/api/engine/status'"
        )
        return CommandResult(
            stdout=json.dumps(
                {"engine": "openclaw", "process": {"running": True}}
            ) + "\n200",
            exit_code=0,
            status="completed",
        )

    def reject_proxy(*args, **kwargs):
        raise AssertionError("SDK probe must not build an HTTP proxy request")

    bind_method(world, SandboxRuntimeClient, "exec_command", exec_command)
    bind_method(world, SandboxRuntimeClient, "build_proxy_request", reject_proxy)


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
