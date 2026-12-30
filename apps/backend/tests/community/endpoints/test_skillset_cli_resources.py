"""Endpoint coverage for SkillSet resource and CLI scope APIs.

The Default CLI list comes from the control plane. The injected
``LocalPassportPlugin`` supplies display metadata, models read failures,
and records calls so the test can check that exclusion retains the grant.
"""
from __future__ import annotations

from agentclaw.community.core.mcp.services._defaults import register_default_cli_items
from agentclaw.community.core.mcp.services.cli_defaults import cli_set_scope
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.skill_center import SkillSetRepository
from agentclaw.community.core.repository.implementations.skill_center.cli_delivery_model import BotCliDelivery
from agentclaw.community.core.models.mcp import SkillSetMCPServer
from agentclaw.community.core.models.skill import SkillSet
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.access import make_staff_user
from tests.community.framework import CaseInput, ExpectError, ExpectSuccess, endpoint_test
from tests.community.framework.device_seams import install_fake_resolver


_SKILL_SET_ID = "1"
_DEFAULT_CLI = "dataphin"
_QUERY = {
    "entity_id": "u_skillset_cli",
    "entity_type": "staff",
    "bot_id": "bot_skillset_cli",
}
_HEADERS = {"x-user-id": "u_skillset_cli"}


def _bind_deps(world, *, default_set: bool = True, engine: str = "openclaw") -> PassportPlugin:
    make_staff_user(world, user_id="u_skillset_cli")
    world.get(BotRepository).insert({
        "bot_id": "bot_skillset_cli",
        "bot_name": "SkillSet CLI Bot",
        "owner_id": "u_skillset_cli",
        "owner_name": "u_skillset_cli",
        "bot_type": "service",
        "status": "ACTIVE",
        "entity_id": "u_skillset_cli",
        "entity_type": "staff",
        "creator_id": "u_skillset_cli",
        "active_engine": engine,
    })
    if default_set:
        # Production Default is platform-owned; user and Bot exclusions are
        # applied later by the Control Plane, not encoded in this membership.
        with world.get(DatabasePlugin).orm_session() as session:
            skill_set = SkillSet(
                name="Default",
                description="Default set",
                user_id="",
                bolt_id="",
                is_default=True,
                is_builtin=False,
                is_active=True,
                engine_type=engine,
                env=get_current_env(),
            )
            session.add(skill_set)
            session.flush()
            session.add(
                SkillSetMCPServer(
                    skill_set_id=skill_set.id,
                    server_code="web-search",
                    name="Web Search",
                    user_id="",
                    env=get_current_env(),
                )
            )
            skill_set_id = str(skill_set.id)
    else:
        skill_set = world.get(SkillSetRepository).create({
            "name": "Custom",
            "description": "Custom set",
            "user_id": "u_skillset_cli",
            "bolt_id": "bot_skillset_cli",
            "is_default": False,
            "is_builtin": False,
            "is_active": 1,
            "engine_type": engine,
        })
        skill_set_id = skill_set["id"]
    assert skill_set_id == _SKILL_SET_ID

    passport = world.get(PassportPlugin)
    cli_items = [
        {"cli_code": "cli.keep", "cli_name": "Keep CLI", "cli_desc": "kept"},
        {"cli_code": _DEFAULT_CLI, "cli_name": "Dataphin CLI", "cli_desc": "platform default"},
    ]
    passport.set_response("query_passport_clis", cli_items)
    passport.set_response("query_agent_passport", {
        "mcps": [{
            "mcp_code": "web-search",
            "mcp_name": "网页搜索",
            "mcp_desc": "通过网页检索获取最新信息",
            "identity_mode": "caller",
        }],
        "clis": [{**item, "identity_mode": "caller"} for item in cli_items],
    })
    return passport


def _tcauth_down(*_args, **_kwargs):
    """AgentPass is unreachable — the boundary failure the endpoints must survive."""
    raise RuntimeError("tcauth down")


def _seed_resources_happy(world) -> None:
    _bind_deps(world)


def _seed_global_default_list(world) -> None:
    _bind_deps(world)


def _seed_resources_cli_query_failure(world) -> None:
    passport = _bind_deps(world)
    passport.set_override("query_agent_passport", _tcauth_down)


def _seed_delete_cli_happy(world) -> None:
    _bind_deps(world)
    install_fake_resolver(world)


def _seed_delete_cli_non_default(world) -> None:
    _bind_deps(world, default_set=False)


def _seed_legacy_default_cli_on_aicoding(world) -> None:
    # aicoding defaults are deployment-owned; register the legacy entry the
    # scenario excludes instead of relying on a built-in community roster.
    register_default_cli_items(
        "aicoding",
        (
            {
                "cli_code": "adev-cli",
                "cli_name": "Adev CLI",
                "cli_desc": "legacy aicoding default",
            },
        ),
    )
    _bind_deps(world, engine="aicoding")


def _seed_delete_cli_query_failure(world) -> None:
    _seed_delete_cli_happy(world)
    passport = world.get(PassportPlugin)
    passport.set_override("query_passport_clis", _tcauth_down)
    passport.set_override("query_agent_passport", _tcauth_down)


def _assert_default_cli_excluded(_response, world, cli_code: str = _DEFAULT_CLI) -> None:
    bot = world.get(BotRepository).get_by_id(_QUERY["bot_id"])
    repository = world.get(CapabilityDesiredStateRepositoryProtocol)
    assert repository.excluded_default_cli_codes(
        scope=cli_set_scope(bot), set_id=int(_SKILL_SET_ID)
    ) == {cli_code}
    calls = world.get(PassportPlugin).calls
    assert not any(
        call.method in {"update_passport", "update_cli_identity_to_agent_principal"}
        for call in calls
    )


def _assert_legacy_cli_excluded_without_delivery(response, world) -> None:
    _assert_default_cli_excluded(response, world, "adev-cli")
    with world.get(DatabasePlugin).orm_session() as session:
        assert session.query(BotCliDelivery).count() == 0


def _assert_passport_grant_does_not_supply_default_cli(response, _world) -> None:
    clis = response.json()["data"][0]["clis"]
    assert "cli.keep" not in {cli["cli_code"] for cli in clis}


def _assert_cli_projection_is_empty(response, _world) -> None:
    assert response.json()["data"][0]["clis"] == []


@endpoint_test(
    method="GET",
    path="/api/skillsets/resources",
    scenario="happy",
    input=CaseInput(query_params=_QUERY, headers=_HEADERS),
    seed=_seed_resources_happy,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": True,
            "data": [
                {
                    "id": _SKILL_SET_ID,
                    "mcps": [{
                        "server_code": "web-search",
                        "name": "网页搜索",
                        "description": "通过网页检索获取最新信息",
                    }],
                    "clis": [{"cli_code": _DEFAULT_CLI, "identity_mode": "caller"}],
                }
            ],
        },
    ),
    extra_assertions=(_assert_passport_grant_does_not_supply_default_cli,),
)
def list_skillset_resources_happy():
    """Current Default CLI uses the identity mode from AgentPass."""


@endpoint_test(
    method="GET",
    path="/api/skillsets",
    scenario="global_default_fallback",
    input=CaseInput(query_params=_QUERY, headers=_HEADERS),
    seed=_seed_global_default_list,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": True,
            "data": [{"name": "Default", "is_default": True}],
        },
    ),
)
def list_skillsets_includes_readable_global_default_without_404():
    """The BFF expands Default members after listing, so this is a full-path regression."""


@endpoint_test(
    method="GET",
    path="/api/skillsets",
    scenario="missing_auth",
    input=CaseInput(query_params=_QUERY, headers={}),
    expect=ExpectError(status=401, json_contains={"detail": "Authentication required"}),
)
def list_skillsets_requires_authentication():
    """The new global-Default regression wire retains its published auth gate."""


@endpoint_test(
    method="GET",
    path="/api/skillsets/resources",
    scenario="cli_query_failure_degrades",
    input=CaseInput(query_params=_QUERY, headers=_HEADERS),
    seed=_seed_resources_cli_query_failure,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": True,
            "data": [
                {
                    "id": _SKILL_SET_ID,
                    "mcps": [{"server_code": "web-search"}],
                }
            ],
        },
    ),
    extra_assertions=(_assert_cli_projection_is_empty,),
)
def list_skillset_resources_degrades_when_cli_query_fails():
    """An AgentPass read failure retains MCP resources and suppresses CLIs."""


@endpoint_test(
    method="GET",
    path="/api/skillsets/resources",
    scenario="missing_auth",
    input=CaseInput(query_params=_QUERY, headers={}),
    expect=ExpectError(status=401, json_contains={"detail": "Authentication required"}),
)
def list_skillset_resources_missing_auth():
    """Missing auth covers the resources endpoint error path."""


@endpoint_test(
    method="DELETE",
    path="/api/skillsets/{skill_set_id}/clis/{resource_code}",
    scenario="happy",
    input=CaseInput(
        path_params={"skill_set_id": _SKILL_SET_ID, "resource_code": _DEFAULT_CLI},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_delete_cli_happy,
    expect=ExpectSuccess(status=200, json_contains={"success": True}),
    extra_assertions=(_assert_default_cli_excluded,),
)
def delete_skillset_cli_happy():
    """Deleting a Default CLI persists a Bot exclusion and retains its Passport grant."""


@endpoint_test(
    method="DELETE",
    path="/api/skillsets/{skill_set_id}/clis/{resource_code}",
    scenario="legacy_default_on_aicoding",
    input=CaseInput(
        path_params={"skill_set_id": _SKILL_SET_ID, "resource_code": "adev-cli"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_legacy_default_cli_on_aicoding,
    expect=ExpectSuccess(status=200, json_contains={"success": True}),
    extra_assertions=(_assert_legacy_cli_excluded_without_delivery,),
)
def delete_legacy_default_cli_on_aicoding():
    """The legacy endpoint can exclude a platform CLI from future bootstrap."""


@endpoint_test(
    method="DELETE",
    path="/api/skillsets/{skill_set_id}/clis/{resource_code}",
    scenario="non_default_set",
    input=CaseInput(
        path_params={"skill_set_id": _SKILL_SET_ID, "resource_code": _DEFAULT_CLI},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_delete_cli_non_default,
    expect=ExpectError(
        status=409,
        json_contains={"detail": "RESOURCE_MANAGED_BY_PLATFORM_POLICY"},
    ),
)
def delete_skillset_cli_rejects_non_default_set():
    """CLI removal is only exposed on the default capability set."""


@endpoint_test(
    method="DELETE",
    path="/api/skillsets/{skill_set_id}/clis/{resource_code}",
    scenario="cli_not_found",
    input=CaseInput(
        path_params={"skill_set_id": _SKILL_SET_ID, "resource_code": "cli.missing"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_delete_cli_happy,
    expect=ExpectError(
        status=404,
        json_contains={"detail": "Default CLI or SkillSet not found"},
    ),
)
def delete_skillset_cli_rejects_missing_cli():
    """An unknown package is absent from the platform Default set."""


@endpoint_test(
    method="DELETE",
    path="/api/skillsets/{skill_set_id}/clis/{resource_code}",
    scenario="query_failure",
    input=CaseInput(
        path_params={"skill_set_id": _SKILL_SET_ID, "resource_code": _DEFAULT_CLI},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_delete_cli_query_failure,
    expect=ExpectSuccess(status=200, json_contains={"success": True}),
    extra_assertions=(_assert_default_cli_excluded,),
)
def delete_skillset_cli_persists_exclusion_when_passport_is_unreachable():
    """The exclusion remains durable when Passport reads fail."""
