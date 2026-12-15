"""Market CLI facts and mutations inside the named Set Apply transaction."""

from agentclaw.community.core.skill_center.errors import SkillSetConflictContext, ConflictingSkillSet

from agentclaw.community.core.models.skill import SkillSet
from agentclaw.community.core.skill_center.cli_models import (
    DefaultSkillSetCliExclusion,
    SkillSetCli,
)
from agentclaw.community.core.skill_center.errors import (
    SkillSetControlPlaneConflictError,
)
from agentclaw.community.core.skill_center.policies.capability_ownership import (
    require_can_join_set,
)

from .cli_control_plane import (
    cli_exclusions,
    delivery_install_codes,
    cli_members,
)


def read_apply_cli_facts(session, scope, defaults, owned_scope, bot_pk):
    exclusions = frozenset(
        (int(row.skill_set_id), row.cli_code)
        for row in cli_exclusions(session, bot_id=scope.bot_id, owner_id=scope.owner_id)
        if row.skill_set_id in defaults
    )
    # Ordinary ownership survives engine switches and deactivation.
    claims = (
        session.query(SkillSetCli.skill_set_id, SkillSetCli.cli_code, SkillSet.engine_type, SkillSet.is_active)
        .join(SkillSet, SkillSet.id == SkillSetCli.skill_set_id)
        .filter(
            owned_scope,
            SkillSet.avernet_tenant == scope.tenant,
            SkillSet.env == scope.env,
            SkillSet.is_default.is_(False),
            SkillSetCli.avernet_tenant == scope.tenant,
            SkillSetCli.env == scope.env,
        )
        .all()
    )
    installs = delivery_install_codes(session, bot_pk) if bot_pk is not None else set()
    direct = installs - {code for _, code, _, _ in claims} - default_cli_supply(scope, exclusions)
    active = {code for _, code, engine, enabled in claims if enabled and engine == scope.engine_type}
    return (
        frozenset(direct | active),
        exclusions,
        frozenset((int(set_id), str(code)) for set_id, code, _, _ in claims),
    )


def default_cli_supply(scope, exclusions):
    return scope.platform_default_clis - {code for _, code in exclusions}


def validate_cli_targets(
    sets, facts, claims, direct, target_direct, before_default, after_default, *, bot_id
):
    current_ids = {item.name: item.id for item in facts if not item.is_default}
    members = set()
    for target in sets:
        for code in target.cli_codes:
            if code in after_default:
                raise SkillSetControlPlaneConflictError(
                    "RESOURCE_MANAGED_BY_PLATFORM_POLICY"
                )
            require_can_join_set(
                is_directly_active=code in direct,
                is_in_another_set=code in members
                or any(
                    claimed == code and set_id != current_ids.get(target.name)
                    for set_id, claimed in claims
                ),
                conflict_context=SkillSetConflictContext(
                    bot_id, "cli", code, code, code,
                    tuple(ConflictingSkillSet(item.id, item.name) for item in facts
                          if (item.id, code) in claims and item.id != current_ids.get(target.name))
                    + tuple(ConflictingSkillSet(current_ids.get(item.name), item.name)
                            for item in sets[:sets.index(target)] if code in item.cli_codes),
                ),
            )
            members.add(code)
    if (after_default - before_default) & (
        members | target_direct | {code for _, code in claims}
    ):
        code = min((after_default - before_default) & (members | target_direct | {code for _, code in claims}))
        raise SkillSetControlPlaneConflictError(
            "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET",
            conflict_context=SkillSetConflictContext(
                bot_id, "cli", code, code, code,
                tuple(ConflictingSkillSet(item.id, item.name) for item in facts if (item.id, code) in claims)
                + tuple(ConflictingSkillSet(current_ids.get(item.name), item.name) for item in sets if code in item.cli_codes),
            ),
        )
    if after_default & target_direct:
        raise SkillSetControlPlaneConflictError("RESOURCE_MANAGED_BY_PLATFORM_POLICY")


def replace_cli_members(session, scope, set_id, target_codes):
    existing = {row.cli_code: row for row in cli_members(session, set_id)}
    desired = set(target_codes)
    for code in existing.keys() - desired:
        session.delete(existing[code])
    for code in sorted(desired - existing.keys()):
        session.add(
            SkillSetCli(
                avernet_tenant=scope.tenant,
                env=scope.env,
                skill_set_id=set_id,
                cli_code=code,
                user_id=scope.owner_id,
            )
        )


def change_cli_exclusions(session, scope, before, after):
    query = cli_exclusions(session, bot_id=scope.bot_id, owner_id=scope.owner_id)
    for set_id, code in sorted(before - after):
        query.filter_by(skill_set_id=set_id, cli_code=code).delete(
            synchronize_session=False
        )
    for set_id, code in sorted(after - before):
        session.add(
            DefaultSkillSetCliExclusion(
                avernet_tenant=scope.tenant,
                user_id=scope.owner_id,
                bot_id=scope.bot_id,
                skill_set_id=set_id,
                cli_code=code,
            )
        )


def cli_delivery_delta(before, after):
    return tuple(
        (code, "install" if code in after else "uninstall")
        for code in sorted(before ^ after)
    )
