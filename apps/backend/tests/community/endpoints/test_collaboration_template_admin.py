"""Registered endpoint cases for the internal template maintenance route."""

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

PATH = "/api/v1/collaboration/task/context_collab/collaboration_templates/{template_record_id}"


def seed(world):
    runtime = world.get(DslProductRuntime)
    actor = ActorContext(PrincipalRef("human", "endpoint-seeder"), "endpoint")
    with actor_context_scope(actor):
        identities = runtime.templates.install_system(actor)
    assert identities == [1, 2, 3, 4]


@endpoint_test(
    method="PATCH",
    path=PATH,
    scenario="unauthenticated_update_has_no_permission_gate",
    seed=seed,
    input=CaseInput(
        path_params={"template_record_id": 1},
        json_body={"expected_revision": 1, "description": "maintenance description"},
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"template_record_id": 1, "revision": 2}},
    ),
)
def updates_without_permission_checks():
    """No authentication dependency or caller authorization gate is consulted."""


@endpoint_test(
    method="PATCH",
    path=PATH,
    scenario="missing_row",
    seed=seed,
    input=CaseInput(
        path_params={"template_record_id": 999999},
        json_body={"expected_revision": 1, "description": "cannot update"},
    ),
    expect=ExpectError(status=404),
)
def missing_template_row():
    """A missing record fails without inserting a row."""
