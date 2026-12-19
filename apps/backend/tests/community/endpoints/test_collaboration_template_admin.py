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
COLLECTION_PATH = "/api/v1/collaboration/task/context_collab/collaboration_templates"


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
    method="POST",
    path=COLLECTION_PATH,
    scenario="unauthenticated_create_product_custom_draft",
    seed=seed,
    input=CaseInput(
        json_body={
            "template_key": "custom-api",
            "template_version": "1",
            "owner_product_key": "todo",
            "name": "Custom API",
            "description": "Created by the internal maintenance route.",
            "dsl": 'single(candidates=["bot-a"])',
            "parameter_schema": {"parameters": {}},
            "required_capabilities": [],
        }
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "data": {
                "template_record_id": 5,
                "revision": 1,
                "created": True,
            }
        },
    ),
)
def creates_product_custom_draft_without_permission_checks():
    """No authentication dependency or caller authorization gate is consulted."""


def conflict_seed(world):
    seed(world)
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.templates import (
        CollaborationTemplate,
    )

    runtime = world.get(DslProductRuntime)
    runtime.templates.register(
        CollaborationTemplate(
            "custom-api",
            "1",
            "product_custom",
            "todo",
            'single(candidates=["existing-bot"])',
            {"parameters": {}},
        ),
        ActorContext(PrincipalRef("human", "endpoint-seeder"), "endpoint"),
    )


def replay_seed(world):
    conflict_seed(world)


@endpoint_test(
    method="POST",
    path=COLLECTION_PATH,
    scenario="exact_definition_replay",
    seed=replay_seed,
    input=CaseInput(
        json_body={
            "template_key": "custom-api",
            "template_version": "1",
            "owner_product_key": "todo",
            "name": "Custom API replay",
            "description": "",
            "dsl": 'single(candidates=["existing-bot"])',
            "parameter_schema": {"parameters": {}},
            "required_capabilities": [],
        }
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "data": {
                "template_record_id": 5,
                "revision": 1,
                "created": False,
            }
        },
    ),
)
def returns_existing_template_for_exact_definition_replay():
    """An exact namespace/key/version/digest replay does not rewrite the row."""


@endpoint_test(
    method="POST",
    path=COLLECTION_PATH,
    scenario="same_version_digest_conflict",
    seed=conflict_seed,
    input=CaseInput(
        json_body={
            "template_key": "custom-api",
            "template_version": "1",
            "owner_product_key": "todo",
            "name": "Custom API conflict",
            "description": "",
            "dsl": 'single(candidates=["different-bot"])',
            "parameter_schema": {"parameters": {}},
            "required_capabilities": [],
        }
    ),
    expect=ExpectError(status=409),
)
def rejects_same_template_version_with_different_digest():
    """The exact product namespace/key/version digest is immutable."""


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
