"""Registered config maintenance cases use real auth, DI, service and SQL."""

from datetime import datetime

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ProductProfileRow,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_repository import (
    SqlProductBusinessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    default_composition,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.profile_config_yaml import (
    encode_config,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from tests.community.factories.access import make_staff_user
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

PATH = "/api/v1/collaboration/task/context_collab/product_profiles/{profile_id}/config"
ADMIN = "100000"  # Existing super-admin callers remain compatible.
EDITOR = "ordinary-user"
STAGES = """stages:
- name: build
  candidates: [{type: bot, uuid: worker}]
  depends_on: []
  acceptance: {condition: tests pass}
"""
CONFIG = encode_config(default_composition(), STAGES)
REPLACEMENT = CONFIG.replace("max_rollouts: 500", "max_rollouts: 450")


def seed(world):
    make_staff_user(world, user_id=ADMIN)
    profile = world.get(SqlProductBusinessRepository).create_profile(
        "maintenance-profile",
        default_composition(),
        STAGES,
        ActorContext(PrincipalRef("human", "original-owner"), "seed"),
        description="do not change",
    )
    assert profile.id == 1
    table = ProductProfileRow.__table__
    with world.get(DatabasePlugin).transactional_orm_session() as session:
        session.execute(
            table.update()
            .where(table.c.id == profile.id)
            .values(
                env="prod",
                avernet_tenant="another-tenant",
                gmt_create=datetime(2020, 1, 2),
                gmt_modified=datetime(2020, 2, 3),
            )
        )


def seed_editor(world):
    seed(world)
    make_staff_user(world, user_id=EDITOR)


def assert_config_unchanged(_response, world):
    table = ProductProfileRow.__table__
    with world.get(DatabasePlugin).orm_session() as session:
        row = session.execute(table.select().where(table.c.id == 1)).mappings().one()
        assert row["config"] == CONFIG


def assert_only_config_changed(response, world):
    table = ProductProfileRow.__table__
    with world.get(DatabasePlugin).orm_session() as session:
        row = session.execute(table.select().where(table.c.id == 1)).mappings().one()
        assert row["config"] == REPLACEMENT
        assert row["name"] == "maintenance-profile"
        assert row["description"] == "do not change"
        assert row["status"] == "ONLINE"
        assert row["creator"] == row["modifer"] == "human:original-owner"
        assert row["env"] == "prod" and row["avernet_tenant"] == "another-tenant"
        assert row["gmt_create"] == datetime(2020, 1, 2)
        assert row["gmt_modified"] == datetime(2020, 2, 3)
    assert response.json()["data"] == {"profile_id": 1}


@endpoint_test(
    method="PUT",
    path=PATH,
    scenario="super_admin_replaces_cross_scope_config",
    seed=seed,
    input=CaseInput(
        headers={"x-user-id": ADMIN},
        path_params={"profile_id": 1},
        json_body={"config": REPLACEMENT},
    ),
    expect=ExpectSuccess(status=200, json_contains={"data": {"profile_id": 1}}),
    extra_assertions=(assert_only_config_changed,),
)
def admin_replaces_config():
    """The real app updates the prod/foreign-tenant row without metadata changes."""


@endpoint_test(
    method="PUT",
    path=PATH,
    scenario="invalid_yaml_is_rejected",
    seed=seed,
    input=CaseInput(
        headers={"x-user-id": ADMIN},
        path_params={"profile_id": 1},
        json_body={"config": "invalid"},
    ),
    expect=ExpectError(status=422),
)
def invalid_config():
    """The real compiler rejects an incomplete document before SQL writes."""


@endpoint_test(
    method="PUT",
    path=PATH,
    scenario="unknown_id_is_not_inserted",
    seed=seed,
    input=CaseInput(
        headers={"x-user-id": ADMIN},
        path_params={"profile_id": 999999},
        json_body={"config": REPLACEMENT},
    ),
    expect=ExpectError(status=404),
)
def missing_profile():
    """Primary-key replacement is not an upsert."""


@endpoint_test(
    method="PUT",
    path=PATH,
    scenario="ordinary_user_replaces_cross_scope_config",
    seed=seed_editor,
    input=CaseInput(
        headers={"x-user-id": EDITOR},
        path_params={"profile_id": 1},
        json_body={"config": REPLACEMENT},
    ),
    expect=ExpectSuccess(status=200, json_contains={"data": {"profile_id": 1}}),
    extra_assertions=(assert_only_config_changed,),
)
def ordinary_user_replaces_config():
    """Any authenticated human may replace the prod/foreign-tenant config."""


@endpoint_test(
    method="PUT",
    path=PATH,
    scenario="login_is_required",
    seed=seed,
    input=CaseInput(
        path_params={"profile_id": 1},
        json_body={"config": REPLACEMENT},
    ),
    expect=ExpectError(status=401),
    extra_assertions=(assert_config_unchanged,),
)
def unauthenticated_user_denied():
    """Removing administrator authorization does not remove authentication."""
