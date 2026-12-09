"""Public app wiring and database-backed operator cases for Default Skill rollout."""

from agentclaw.community.api.default_skill_allowlist_ops import (
    AllowlistEdit,
    DefaultSkillAllowlistOpsProtocol,
)
from agentclaw.community.core.models.skill import Skill
from agentclaw.community.plugin_api.database import DatabasePlugin
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)


_ROOT = "/api/ops/default-skill-allowlist"
_HEADERS = {"x-user-id": "1234"}
_PATH = {"skill_id": 4839}


def _seed_skill(world) -> None:
    database = world.get(DatabasePlugin)
    with database.orm_session() as session:
        session.add(
            Skill(
                id=_PATH["skill_id"],
                name="candidate",
                git_path="git://candidate",
                env="dev",
            )
        )


def _seed_rule(world) -> None:
    _seed_skill(world)
    world.get(DefaultSkillAllowlistOpsProtocol).edit(
        AllowlistEdit("put", _PATH["skill_id"], 0), actor_id="1234"
    )


@endpoint_test(
    method="GET",
    path=_ROOT,
    scenario="happy",
    input=CaseInput(headers=_HEADERS),
    seed=_seed_rule,
    expect=ExpectSuccess(
        json_contains={
            "revision": 1,
            "enabled": True,
            "rules": [{"skill_id": _PATH["skill_id"], "staff_ids": []}],
        }
    ),
)
def list_current_tenant_rules():
    """The operator can read current tenant rules."""


@endpoint_test(
    method="GET",
    path=_ROOT,
    scenario="error",
    input=CaseInput(),
    expect=ExpectError(status=401),
)
def reject_unauthenticated_rules():
    """An unauthenticated request cannot read the staff list."""


@endpoint_test(
    method="PUT",
    path=_ROOT + "/{skill_id}",
    scenario="happy",
    input=CaseInput(
        headers=_HEADERS,
        path_params=_PATH,
        json_body={"staff_ids": [], "expected_revision": 0},
    ),
    seed=_seed_skill,
    expect=ExpectSuccess(
        json_contains={
            "revision": 1,
            "enabled": True,
            "rules": [{"skill_id": _PATH["skill_id"], "staff_ids": []}],
        }
    ),
)
def prepare_rule_before_default_membership():
    """The operator can gate a Skill before it enters a Default Set."""


@endpoint_test(
    method="PUT",
    path=_ROOT + "/{skill_id}",
    scenario="error",
    input=CaseInput(
        headers=_HEADERS,
        path_params=_PATH,
        json_body={"staff_ids": [], "expected_revision": 0},
    ),
    seed=_seed_rule,
    expect=ExpectError(
        status=409, json_contains={"detail": {"code": "REVISION_CONFLICT"}}
    ),
)
def reject_stale_put():
    """A stale revision cannot overwrite current configuration."""


@endpoint_test(
    method="PATCH",
    path=_ROOT + "/{skill_id}/staffs",
    scenario="happy",
    input=CaseInput(
        headers=_HEADERS,
        path_params=_PATH,
        json_body={"add_staff_ids": ["42"], "expected_revision": 1},
    ),
    seed=_seed_rule,
    expect=ExpectSuccess(
        json_contains={
            "revision": 2,
            "rules": [{"skill_id": _PATH["skill_id"], "staff_ids": ["000042"]}],
        }
    ),
)
def add_staff():
    """The operator can expand rollout using normalized staff IDs."""


@endpoint_test(
    method="PATCH",
    path=_ROOT + "/{skill_id}/staffs",
    scenario="error",
    input=CaseInput(
        headers=_HEADERS,
        path_params=_PATH,
        json_body={"add_staff_ids": ["42"], "expected_revision": 0},
    ),
    expect=ExpectError(
        status=404, json_contains={"detail": {"code": "RULE_NOT_FOUND"}}
    ),
)
def reject_patch_without_rule():
    """Incremental edits require a prepared rule."""


@endpoint_test(
    method="DELETE",
    path=_ROOT + "/{skill_id}",
    scenario="happy",
    input=CaseInput(
        headers=_HEADERS, path_params=_PATH, query_params={"expected_revision": 1}
    ),
    seed=_seed_rule,
    expect=ExpectSuccess(json_equals={"revision": 2, "enabled": True, "rules": []}),
)
def delete_rule_to_restore_default_supply():
    """Deleting the last rule leaves a durable revision and empty policy."""


@endpoint_test(
    method="DELETE",
    path=_ROOT + "/{skill_id}",
    scenario="error",
    input=CaseInput(
        headers=_HEADERS, path_params=_PATH, query_params={"expected_revision": 0}
    ),
    seed=_seed_rule,
    expect=ExpectError(
        status=409, json_contains={"detail": {"code": "REVISION_CONFLICT"}}
    ),
)
def reject_stale_delete():
    """An obsolete revision cannot remove a newer rule."""


_PROTECTED_CONFIG_SELECTOR = {
    "business_code": "skill_installation",
    "param_code": "default_skill_owner_allowlist",
}


@endpoint_test(
    method="POST",
    path="/api/v1/common-config/get",
    scenario="allowlist_private",
    input=CaseInput(headers=_HEADERS, json_body=_PROTECTED_CONFIG_SELECTOR),
    expect=ExpectError(status=403),
    seed=_seed_rule,
)
def generic_config_cannot_read_staff_rule():
    """Rules are visible through the dedicated operator API."""


@endpoint_test(
    method="POST",
    path="/api/v1/common-config/value",
    scenario="allowlist_private",
    input=CaseInput(headers=_HEADERS, json_body=_PROTECTED_CONFIG_SELECTOR),
    expect=ExpectError(status=403),
    seed=_seed_rule,
)
def generic_value_cannot_read_staff_rule():
    """The value shortcut applies the same visibility rule."""
