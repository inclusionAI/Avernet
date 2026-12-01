"""Internal Todo aliases exercise the same public contracts behind browser login.

The internal adapter deliberately reuses the public Todo handlers. Instead of
hand-copying dozens of cases and letting the aliases drift, this module clones
registered public product cases to ``/api/v1/collaboration/tasks`` and adds the
local internal identity header. The cloned body, seed, and assertions remain one
logic path with only the route prefix changed.
"""

from __future__ import annotations

from dataclasses import replace

from injector import singleton

from agentclaw.community.api.bot_inventory_service import (
    BotInventoryServiceProtocol,
)
from agentclaw.community.core.bot_inventory.adapters.noop_business_space import (
    NoopBusinessSpaceContext,
)
from agentclaw.community.core.bot_inventory.protocols import (
    BusinessSpaceContextProtocol,
)
from tests.community.endpoints.todo_endpoint_support import (
    USER_ID,
    enable_public_auth,
    principal_headers,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)
from tests.community.framework.case import EndpointCase
from tests.community.framework.registry import ENDPOINT_CASES

_PUBLIC_TASK_PREFIX = "/openapi/v1/collaboration/tasks"
_INTERNAL_TASK_PREFIX = "/api/v1/collaboration/tasks"
_IMPERSONATED_SCENARIOS = {"wrong_user", "forbidden"}


def _internal_user(case: EndpointCase) -> str:
    supplied = str(case.input.query_params.get("user_id") or "")
    if case.scenario in _IMPERSONATED_SCENARIOS or not supplied:
        return USER_ID
    return supplied


def _clone_to_internal(case: EndpointCase) -> EndpointCase | None:
    if not case.path.startswith(_PUBLIC_TASK_PREFIX):
        return None
    task_path = case.path.removeprefix(_PUBLIC_TASK_PREFIX)
    mirrored_prefixes = (
        "/todos",
        "/bot-teams",
        "/todo-templates",
        "/todo-template-capabilities",
    )
    if not any(
        task_path == prefix or task_path.startswith(prefix + "/")
        for prefix in mirrored_prefixes
    ):
        return None
    headers = dict(case.input.headers)
    headers["x-user-id"] = _internal_user(case)
    input = replace(case.input, headers=headers)
    return replace(
        case,
        path=_INTERNAL_TASK_PREFIX + task_path,
        input=input,
    )


for _public_case in list(ENDPOINT_CASES):
    _internal_case = _clone_to_internal(_public_case)
    if _internal_case is not None:
        ENDPOINT_CASES.append(_internal_case)


def _clone_space_members_case(case: EndpointCase) -> EndpointCase:
    """Bridge the one Space read outside the public Task prefix to Todo."""
    internal_user = "spaces-endpoint-user"
    if case.scenario in _IMPERSONATED_SCENARIOS:
        internal_user = "spaces-endpoint-user"
    headers = dict(case.input.headers)
    headers["x-user-id"] = internal_user
    input = replace(case.input, headers=headers)
    return replace(
        case,
        path="/api/v1/collaboration/tasks/spaces/{space_id}/members",
        input=input,
    )


for _space_case in list(ENDPOINT_CASES):
    if (
        _space_case.method == "GET"
        and _space_case.path == "/openapi/v1/bots/spaces/{space_id}/members"
        and _space_case.scenario in {"happy", "wrong_user"}
    ):
        ENDPOINT_CASES.append(_clone_space_members_case(_space_case))


class _EmptyInventory:
    def list_items(self, **_kwargs):
        return [], 0


def _bind_internal_bot_inventory(world):
    enable_public_auth(world)
    world.injector.binder.bind(
        BotInventoryServiceProtocol,
        to=_EmptyInventory(),
        scope=singleton,
    )
    world.injector.binder.bind(
        BusinessSpaceContextProtocol,
        to=NoopBusinessSpaceContext(),
        scope=singleton,
    )


@endpoint_test(
    method="GET",
    path=f"{_INTERNAL_TASK_PREFIX}/bots",
    scenario="happy",
    input=CaseInput(
        query_params={"user_id": USER_ID, "page": 1, "page_size": 10},
        headers={**principal_headers(), "x-user-id": USER_ID},
    ),
    seed=_bind_internal_bot_inventory,
    expect=ExpectSuccess(json_contains={"code": 200000, "data": {"items": []}}),
)
def list_internal_bots_from_task_api_ok():
    """The Todo internal surface returns the caller's Bot inventory."""


@endpoint_test(
    method="GET",
    path=f"{_INTERNAL_TASK_PREFIX}/bots",
    scenario="wrong_user",
    input=CaseInput(
        query_params={"user_id": "someone-else", "page": 1, "page_size": 10},
        headers={**principal_headers(), "x-user-id": USER_ID},
    ),
    seed=_bind_internal_bot_inventory,
    expect=ExpectError(status=403),
)
def list_internal_bots_from_task_api_forbidden():
    """The internal Bot read cannot select another Human's inventory."""
