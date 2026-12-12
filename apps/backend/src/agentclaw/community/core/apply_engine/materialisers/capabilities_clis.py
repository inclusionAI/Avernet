"""Resolve market CLI identities and Default exceptions for the capability target."""

from agentclaw.community.core.acli_clis.service import ACLI_ENGINES
from agentclaw.community.core.apply_engine.desired_state import DefaultSkillSetRef
from agentclaw.community.core.apply_engine.registry import ResolveFailure
from agentclaw.community.core.skill_center.skill_set_apply import DefaultExclusionChange
from agentclaw.community.utils.cli_catalog import catalog_cli_code


def resolve_clis(engine_type, target, snapshot, groups):
    direct = (
        {entry.cli_code for entry in target.clis.entries}
        if target.clis is not None
        else set()
    )
    holders = {}
    for set_id, code in snapshot.ordinary_cli_claims:
        holders.setdefault(code, set()).add(set_id)
    current_direct = snapshot.direct_cli_codes
    current_sets = {item.name: item.id for item in snapshot.sets if not item.is_default}
    failures = []

    def fail(identity, reason):
        failures.append(ResolveFailure(identity, reason))

    def validate(code, identity):
        if engine_type not in ACLI_ENGINES:
            fail(identity, "Engine does not support market CLIs")
        if not code or catalog_cli_code({"cli_code": code}) != code:
            fail(identity, "cli_code must be a bare package name")

    for code in sorted(direct):
        identity = "clis/" + code
        validate(code, identity)
        if code in holders:
            fail(identity, "APPLY_SET_SUPPLIED: CLI belongs to a SkillSet")

    defaults = snapshot.scope.platform_default_clis
    default_keys = {
        (item.id, code)
        for item in snapshot.sets
        if item.is_default
        for code in defaults
    }
    exclusions = snapshot.cli_exclusions
    excluded_codes = frozenset()
    if target.skill_sets is not None:
        default_ref = next(
            (item for item in target.skill_sets.entries if isinstance(item, DefaultSkillSetRef)),
            None,
        )
        excluded_codes = (
            defaults if default_ref is None else defaults.intersection(default_ref.excluded_clis)
        )
        exclusions = frozenset(key for key in default_keys if key[1] in excluded_codes)
    claimed_defaults = direct & defaults
    exclusions |= {key for key in default_keys if key[1] in claimed_defaults}
    if not default_keys and (excluded_codes or claimed_defaults):
        fail(
            "skill_sets/default",
            "Default scope is missing; platform policy CLI cannot be excluded",
        )

    effective_defaults = defaults - {code for _, code in exclusions}
    desired_members = set()
    for group in groups:
        identity = "skill_sets/" + group.name
        for code in group.clis:
            validate(code, identity)
            if code in direct or code in desired_members:
                fail(identity, f"{code}: RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET")
            if holders.get(code, set()) - {current_sets.get(group.name)}:
                fail(identity, f"{code}: RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET")
            if code in current_direct:
                fail(identity, f"{code}: RESOURCE_DIRECT_ACTIVE")
            if code in effective_defaults:
                fail(identity, f"{code}: RESOURCE_MANAGED_BY_PLATFORM_POLICY")
            desired_members.add(code)

    restored = effective_defaults & {code for _, code in snapshot.cli_exclusions}
    retained_direct = current_direct if target.clis is None else direct
    if restored & (holders.keys() | desired_members | retained_direct):
        fail(
            "skill_sets/default",
            "Default CLI restoration conflicts with Direct or ordinary SkillSet ownership",
        )

    return DefaultExclusionChange(
        add_clis=frozenset(exclusions - snapshot.cli_exclusions),
        remove_clis=frozenset(snapshot.cli_exclusions - exclusions),
    ), tuple(failures)
