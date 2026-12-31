"""Single-target cron write handlers degrade a transport ``DeviceOfflineError``.

The owning transport boundary translates a deterministic "device no longer
exists" condition into the provider-neutral ``DeviceOfflineError`` (a
``RuntimeError``, not a ``DeviceAdapterHTTPStatusError``). Without an explicit
handler the single-target create / update / delete paths would fall through to
``except Exception`` -> ERROR + ``error_code=500``; these cases pin the
``device_unavailable`` (503, WARNING, no ERROR) degradation shared with the
multi-instance write fan-out, driven through the real request path.

The failure is injected at the cron relay service's DI seam
(:func:`bind_failing_method`) — a "device no longer exists" outcome is a
boundary condition no request body can reproduce, so its mapping is covered by
substituting the service edge while everything inside the request path stays
real.
"""

from __future__ import annotations

from agentclaw.community.api.cron_relay_service import CronRelayServiceProtocol
# ``DeviceOfflineError`` is sourced from the cron router (the changed production
# boundary whose ``except DeviceOfflineError -> _device_unavailable_response`` branch
# these cases pin) rather than its canonical home in ``device_context``: the router
# re-exports the contract type it handles, and importing it here ties the regression
# to the boundary under test.
from agentclaw.community.adapters.http.cron.router import DeviceOfflineError
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_bot
from tests.community.factories.devices import make_active_local_device
from tests.community.framework import (
    CaseInput,
    ExpectError,
    bind_failing_method,
    endpoint_test,
)

_DEVICE_OFFLINE_ERROR = DeviceOfflineError("device no longer available")


def _seed_bot_with_owner(world) -> None:
    """Seed a bot with owner + an ACTIVE local device so identity resolution
    reaches the cron relay service call (the seam that raises
    ``DeviceOfflineError``) over a real request path."""
    make_staff_user(world, user_id="u_owner")
    binding_id = make_active_local_device(world, owner_id="u_owner")
    make_bot(
        world,
        bot_id="bot_test",
        owner_id="u_owner",
        owner_name="Owner User",
        bot_type="service",
        status="ACTIVE",
        binding_id=binding_id,
    )


def _expected_device_offline_failure(bot_id: str) -> dict:
    return {
        "success": False,
        "error_code": 503,
        "failed_targets": [
            {
                "bot_id": bot_id,
                "reason": "device_unavailable",
                "message": "device no longer available",
            }
        ],
    }


def _seed_create_cron_device_offline(world) -> None:
    _seed_bot_with_owner(world)
    bind_failing_method(
        world, CronRelayServiceProtocol, "create_cron", _DEVICE_OFFLINE_ERROR
    )


def _seed_update_cron_device_offline(world) -> None:
    _seed_bot_with_owner(world)
    bind_failing_method(
        world, CronRelayServiceProtocol, "update_cron", _DEVICE_OFFLINE_ERROR
    )


def _seed_delete_cron_device_offline(world) -> None:
    _seed_bot_with_owner(world)
    bind_failing_method(
        world, CronRelayServiceProtocol, "delete_cron", _DEVICE_OFFLINE_ERROR
    )


@endpoint_test(
    method="POST",
    path="/api/cron",
    scenario="create_cron_device_offline",
    input=CaseInput(
        headers={"x-user-id": "u_owner"},
        json_body={
            "bot_id": "bot_test",
            "name": "test cron",
            "schedule": "0 * * * *",
            "command": "echo hello",
        },
    ),
    seed=_seed_create_cron_device_offline,
    expect=ExpectError(
        status=200,
        json_contains=_expected_device_offline_failure("bot_test"),
    ),
)
def create_cron_device_offline_is_retryable_unavailable():
    """create_cron degrades a transport DeviceOfflineError to a retryable 503
    device_unavailable failure target at WARNING, not the ERROR-level 500 path."""


@endpoint_test(
    method="PUT",
    path="/api/cron/{task_id}",
    scenario="update_cron_device_offline",
    input=CaseInput(
        headers={"x-user-id": "u_owner"},
        query_params={"bot_id": "bot_test"},
        path_params={"task_id": "task_001"},
        json_body={
            "name": "updated cron",
            "schedule": "*/5 * * * *",
        },
    ),
    seed=_seed_update_cron_device_offline,
    expect=ExpectError(
        status=200,
        json_contains=_expected_device_offline_failure("bot_test"),
    ),
)
def update_cron_device_offline_is_retryable_unavailable():
    """update_cron degrades a transport DeviceOfflineError to a retryable 503
    device_unavailable failure target at WARNING, not the ERROR-level 500 path."""


@endpoint_test(
    method="DELETE",
    path="/api/cron/{task_id}",
    scenario="delete_cron_device_offline",
    input=CaseInput(
        headers={"x-user-id": "u_owner"},
        query_params={"bot_id": "bot_test"},
        path_params={"task_id": "task_001"},
    ),
    seed=_seed_delete_cron_device_offline,
    expect=ExpectError(
        status=200,
        json_contains=_expected_device_offline_failure("bot_test"),
    ),
)
def delete_cron_device_offline_is_retryable_unavailable():
    """delete_cron degrades a transport DeviceOfflineError to a retryable 503
    device_unavailable failure target at WARNING, not the ERROR-level 500 path."""
