"""Endpoint cases for the System Default SkillSet and its exclusions."""

from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)
from agentclaw.community.plugin_api.mcp_center import MCPCenterPlugin
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from tests.community.endpoints.test_openapi_skill_sets import (
    _BOT_ID,
    _OWNER,
    _TENANT,
    _assert_reconciled,
    _case,
    _seed,
)
from tests.community.framework import ExpectError, ExpectSuccess


_DEFAULT_SET_PARAMS = {
    "bot_id": _BOT_ID,
    "set_id": "2",
    "skill_id": "1",
    "server_code": "mcp.default",
}


def _seed_default_member(world) -> None:
    """The Bot's own Default Set holding skill 1 and one MCP, both flushed."""
    from agentclaw.community.core.models.mcp import (
        BotMCPInstallation,
        SkillSetMCPServer,
    )
    from agentclaw.community.core.models.skill import (
        BotSkillInstallation,
        SkillSet,
        SkillSetSkill,
    )
    from agentclaw.community.plugin_api.database import DatabasePlugin
    from agentclaw.community.utils.env_utils import get_current_env

    _seed(world)
    with avernet_tenant_scope(_TENANT):
        env = get_current_env()
        with world.get(DatabasePlugin).transactional_orm_session() as session:
            default = SkillSet(
                name="Default",
                user_id=_OWNER,
                bolt_id=_BOT_ID,
                engine_type="openclaw",
                is_default=True,
                is_active=True,
                env=env,
            )
            session.add(default)
            session.flush()
            assert str(default.id) == _DEFAULT_SET_PARAMS["set_id"]
            session.add_all(
                [
                    SkillSetSkill(
                        skill_set_id=default.id, skill_id=1, env=env
                    ),
                    SkillSetMCPServer(
                        skill_set_id=default.id,
                        server_code="mcp.default",
                        name="Default MCP",
                        env=env,
                    ),
                    BotSkillInstallation(
                        bot_id=_BOT_ID, owner_id=_OWNER, skill_id=1, env=env
                    ),
                    BotMCPInstallation(
                        bot_id=_BOT_ID,
                        owner_id=_OWNER,
                        server_code="mcp.default",
                        env=env,
                    ),
                ]
            )


def _seed_excluded_default_member(world) -> None:
    _seed_default_member(world)
    with avernet_tenant_scope(_TENANT):
        world.get(CapabilityDesiredStateRepositoryProtocol).exclude_default_skill(
            bot_id=_BOT_ID, owner_id=_OWNER, set_id="2", skill_id="1",
            engine_type="openclaw", default_engine_types=("openclaw",),
        )


def _seed_excluded_default_mcp(world) -> None:
    _seed_default_member(world)
    with avernet_tenant_scope(_TENANT):
        world.get(CapabilityDesiredStateRepositoryProtocol).exclude_default_mcp(
            bot_id=_BOT_ID, owner_id=_OWNER, set_id="2",
            server_code="mcp.default",
            engine_type="openclaw", default_engine_types=("openclaw",),
        )
    world.get(MCPCenterPlugin).set_override(
        "get_mcp_detail",
        lambda server_code: {
            "serverCode": server_code,
            "runMode": "REMOTE",
            "endpoints": [{
                "networkType": "OFFICE",
                "env": "PROD",
                "transportProtocol": "STREAMABLE_HTTP",
                "url": "https://mcp.example.test/streamable/mcp",
            }],
        },
    )


def _seed_excluded_platform_default_mcp(world) -> None:
    _seed_default_member(world)
    server_code = "mcp.ant.antprocessai.anttaskmcp"
    with avernet_tenant_scope(_TENANT):
        world.get(CapabilityDesiredStateRepositoryProtocol).exclude_default_mcp(
            bot_id=_BOT_ID,
            owner_id=_OWNER,
            set_id="2",
            server_code=server_code,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            platform_default_codes=frozenset({server_code}),
        )


def _excluded_skill_ids(world) -> set[int]:
    with avernet_tenant_scope(_TENANT):
        return world.get(
            CapabilityDesiredStateRepositoryProtocol
        ).excluded_default_skill_ids(bot_id=_BOT_ID, owner_id=_OWNER, set_id="2")


def _excluded_mcp_codes(world) -> set[str]:
    with avernet_tenant_scope(_TENANT):
        return world.get(
            CapabilityDesiredStateRepositoryProtocol
        ).excluded_default_mcp_codes(bot_id=_BOT_ID, owner_id=_OWNER, set_id="2")


def _assert_skill_excluded(_response, world) -> None:
    assert _excluded_skill_ids(world) == {1}
    _assert_reconciled(_response, world)


def _assert_skill_unexcluded(_response, world) -> None:
    assert _excluded_skill_ids(world) == set()
    _assert_reconciled(_response, world)


def _assert_mcp_excluded(_response, world) -> None:
    assert _excluded_mcp_codes(world) == {"mcp.default"}
    _assert_reconciled(_response, world)


def _assert_mcp_unexcluded(_response, world) -> None:
    assert _excluded_mcp_codes(world) == set()
    _assert_reconciled(_response, world)


def _assert_default_mcp_projection(response, _world) -> None:
    codes = {item["server_code"] for item in response.json()["data"]}
    assert "mcp.default" in codes
    assert "mcp.ant.antprocessai.anttaskmcp" in codes


def _assert_excluded_default_mcp_absent(response, _world) -> None:
    codes = {item["server_code"] for item in response.json()["data"]}
    assert "mcp.ant.antprocessai.anttaskmcp" not in codes
    assert "mcp.ant.arkai.dimamcpserver" in codes


def _assert_excluded_persisted_default_mcp_absent(response, _world) -> None:
    codes = {item["server_code"] for item in response.json()["data"]}
    assert "mcp.default" not in codes
    assert "mcp.ant.antprocessai.anttaskmcp" in codes


@_case(
    "GET",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps",
    "lists_default_members_and_platform_defaults",
    ExpectSuccess(status=200),
    seed=_seed_default_member,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_default_mcp_projection,),
)
def list_default_mcps_projects_platform_defaults():
    """Default Set reads include code policy as well as persisted members."""


@_case(
    "GET",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps",
    "filters_excluded_default_mcp",
    ExpectSuccess(status=200),
    seed=_seed_excluded_platform_default_mcp,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_excluded_default_mcp_absent,),
)
def list_default_mcps_filters_bot_exclusions():
    """A Bot exclusion hides that Default Set MCP from the read projection."""


@_case(
    "GET",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps",
    "filters_excluded_persisted_default_mcp",
    ExpectSuccess(status=200),
    seed=_seed_excluded_default_mcp,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_excluded_persisted_default_mcp_absent,),
)
def list_default_mcps_filters_persisted_membership_exclusions():
    """Default exclusions apply to persisted members and code policy alike."""


@_case(
    "DELETE",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
    "excludes_default_member",
    ExpectSuccess(status=200, json_contains={"data": {"changed": True}}),
    seed=_seed_default_member,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_skill_excluded,),
)
def remove_default_member_excludes():
    """Removing a Default-Set member writes the per-Bot exclusion (E.11)."""


@_case(
    "PUT",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
    "unexcludes_default_member",
    ExpectSuccess(status=200, json_contains={"data": {"changed": True}}),
    seed=_seed_excluded_default_member,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_skill_unexcluded,),
)
def add_excluded_default_member_unexcludes():
    """Adding an excluded member back removes the exclusion, never the API."""


@_case(
    "PUT",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
    "default_membership_stays_immutable",
    ExpectError(status=409, json_contains={"code": 409204}),
    seed=_seed_default_member,
    path_params=_DEFAULT_SET_PARAMS,
)
def add_new_default_member_refused():
    """A non-excluded skill cannot join the Default Set."""


@_case(
    "DELETE",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}",
    "excludes_default_mcp",
    ExpectSuccess(status=200, json_contains={"data": {"changed": True}}),
    seed=_seed_default_member,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_mcp_excluded,),
)
def remove_default_mcp_excludes():
    pass


@_case(
    "PUT",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}",
    "unexcludes_default_mcp",
    ExpectSuccess(status=200, json_contains={"data": {"changed": True}}),
    seed=_seed_excluded_default_mcp,
    path_params=_DEFAULT_SET_PARAMS,
    extra=(_assert_mcp_unexcluded,),
)
def add_excluded_default_mcp_unexcludes():
    pass


@_case(
    "PUT",
    "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}",
    "default_mcp_membership_stays_immutable",
    ExpectError(status=409, json_contains={"code": 409204}),
    seed=_seed_default_member,
    path_params={**_DEFAULT_SET_PARAMS, "server_code": "mcp.never-member"},
)
def add_new_default_mcp_refused():
    pass
