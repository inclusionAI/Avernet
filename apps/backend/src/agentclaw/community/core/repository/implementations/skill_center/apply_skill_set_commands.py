"""One transaction for an Apply's named Sets and Default member deltas."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from itertools import batched
from typing import Any, Mapping

from sqlalchemy.orm import Session

from agentclaw.community.core.acli_clis.errors import AcliBotNotRunningError

from agentclaw.community.core.skill_center.default_skill_allowlist import DefaultSkillEligibility, UNRESTRICTED, is_platform_default
from agentclaw.community.core.models.skill import Skill, SkillSet, SkillSetSkill
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import (
    find_capability_bot,
    require_locked_capability_bot,
)
from .apply_cli_commands import (
    change_cli_exclusions,
    cli_delivery_delta,
    default_cli_supply,
    read_apply_cli_facts,
    replace_cli_members,
    validate_cli_targets,
)
from .cli_control_plane import cli_members
from .cli_delivery_model import stage_cli_deliveries
from agentclaw.community.core.models.mcp import SkillSetMCPServer
from agentclaw.community.core.mcp.services.cli_defaults import default_cli_items
from agentclaw.community.core.models.skill_installation_source import (
    SkillInstallationSourceKind,
)
from agentclaw.community.core.repository.capability_desired_state_types import (
    DesiredStateMutation,
)
from agentclaw.community.core.repository.implementations.skill_center.bot_skillset_installations import (
    center_membership_skill_uuid,
    available_published_version_skill_ids,
    set_member_skill_ids,
    resolved_default_members,
)
from agentclaw.community.core.repository.implementations.skill_center.skill_mcp_dependencies import (
    skill_projection_mcp_dependency_codes,
)
from agentclaw.community.core.repository.implementations.skill_center.tables import (
    default_exclusions,
    skill_installations,
    mcp_installations,
    bot_mcp_configs,
)
from agentclaw.community.core.skill_center.cli_models import SkillSetCli
from agentclaw.community.core.skill_center.errors import (
    SkillSetControlPlaneConflictError,
    SkillSetControlPlaneNotFoundError,
)
from agentclaw.community.core.skill_center.offline_policy import require_skill_online
from agentclaw.community.core.skill_center.default_members import effective_default_members
from agentclaw.community.log import get_logger
from agentclaw.community.core.skill_center.policies.capability_ownership import (
    require_can_join_set,
)
from agentclaw.community.core.skill_center.skill_set_apply import (
    BotCapabilityScope,
    DefaultExclusionChange,
    ResolvedSkillSetWrite,
    SkillSetSnapshot,
    SkillSetApplySnapshot,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()

def require_apply_scope(scope: BotCapabilityScope) -> None:
    if scope.tenant != get_current_avernet_tenant() or scope.env != get_current_env():
        raise SkillSetControlPlaneConflictError("CAPABILITY_SCOPE_CHANGED")


class ApplySkillSetCommands:
    def _apply_facts(self, session, rows, *, direct_only: bool = False):
        skills_by_set = defaultdict(list)
        mcps_by_set = defaultdict(list)
        clis_by_set = defaultdict(list)
        for ids in batched((row.id for row in rows), 500):
            for member in self._scope(session.query(SkillSetSkill), SkillSetSkill).filter(
                SkillSetSkill.skill_set_id.in_(ids)
            ):
                skills_by_set[member.skill_set_id].append(member)
            if not direct_only:
                for member in self._scope(session.query(SkillSetMCPServer), SkillSetMCPServer).filter(
                    SkillSetMCPServer.skill_set_id.in_(ids)
                ):
                    mcps_by_set[member.skill_set_id].append(member)
                for set_id, cli_code in self._scope(
                    session.query(SkillSetCli.skill_set_id, SkillSetCli.cli_code), SkillSetCli
                ).filter(SkillSetCli.skill_set_id.in_(ids)):
                    clis_by_set[set_id].append(cli_code)
        result = []
        for row in rows:
            skills = skills_by_set[row.id]
            mcps = mcps_by_set[row.id]
            result.append(
                SkillSetSnapshot(
                    int(row.id),
                    str(row.name),
                    row.description,
                    bool(row.is_default),
                    bool(row.is_default or row.is_active),
                    tuple(sorted({int(member.skill_id) for member in skills})),
                    tuple(sorted({str(member.server_code) for member in mcps})),
                    tuple(
                        sorted(
                            (int(member.skill_id), member.skill_uuid)
                            for member in skills
                        )
                    ),
                    cli_codes=() if row.is_default else tuple(sorted(clis_by_set[row.id])),
                    is_platform_default=is_platform_default(row.is_default, row.user_id, row.bolt_id),
                )
            )
        return tuple(result)

    def _apply_reference_sets(self, session, assets):
        """Include memberships anywhere in scope, including historical UUID aliases."""
        references = defaultdict(set)
        for batch in batched(assets, 500):
            ids = [asset.id for asset in batch]
            by_id = self._scope(
                session.query(SkillSetSkill.skill_id, SkillSetSkill.skill_set_id), SkillSetSkill
            ).filter(SkillSetSkill.skill_id.in_(ids))
            for skill_id, set_id in by_id:
                references[skill_id].add(set_id)
            uuid_ids = [asset.id for asset in batch if asset.skill_uuid]
            if uuid_ids:
                by_uuid = session.query(Skill.id, SkillSetSkill.skill_set_id).join(
                    SkillSetSkill, SkillSetSkill.skill_uuid == Skill.skill_uuid
                ).filter(Skill.id.in_(uuid_ids))
                for skill_id, set_id in self._scope(by_uuid, SkillSetSkill):
                    references[skill_id].add(set_id)
        return {int(asset.id): frozenset(references[asset.id]) for asset in assets}

    def _apply_cli_facts(self, session, scope, defaults, bot_pk):
        return read_apply_cli_facts(
            session, scope, defaults,
            self._owned_set_scope(bot_id=scope.bot_id, owner_id=scope.owner_id, engine_type=None),
            bot_pk,
        )

    def read_apply_snapshot(
        self, *, scope: BotCapabilityScope, platform_default_codes: frozenset[str],
        include_skill_policy: bool = True,
    ) -> SkillSetApplySnapshot:
        return self._read_apply_snapshot(
            scope, platform_default_codes, direct_only=False, include_skill_policy=include_skill_policy,
        )

    def read_direct_skill_snapshot(self, *, scope: BotCapabilityScope) -> SkillSetApplySnapshot:
        return self._read_apply_snapshot(
            scope, frozenset(), direct_only=True, include_skill_policy=True,
        )

    def _read_apply_snapshot(
        self, scope: BotCapabilityScope, platform_default_codes: frozenset[str], *,
        direct_only: bool, include_skill_policy: bool,
    ) -> SkillSetApplySnapshot:
        require_apply_scope(scope)
        eligibility = (
            self.default_skill_eligibility(bot_id=scope.bot_id, owner_id=scope.owner_id, staff_id=scope.staff_id)
            if include_skill_policy else UNRESTRICTED
        )
        with self._db.orm_session() as session:
            rows = self._bot_sets(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                engine_type=scope.engine_type,
                default_engine_types=scope.default_engine_types,
            )
            sets = self._apply_facts(session, rows, direct_only=direct_only)
            defaults = {item.id for item in sets if item.is_default}
            installed = self._installations(session, scope.bot_id, scope.owner_id)
            ids = installed | {skill for item in sets for skill in item.skill_ids}
            uuids = {uuid for item in sets for _, uuid in item.skill_references if uuid}
            asset_scope = Skill.id.in_(ids) | Skill.skill_uuid.in_(uuids)
            if not direct_only:
                asset_scope |= (
                    (Skill.user_id == scope.owner_id)
                    & (Skill.bolt_id == scope.bot_id)
                    & Skill.git_path.like("local://%")
                )
            assets = (
                self._scope(session.query(Skill), Skill)
                .filter(asset_scope)
                .order_by(Skill.id)
                .all()
            )
            skills = []
            published_ids = available_published_version_skill_ids(
                self._scope, session, {int(asset.id) for asset in assets}
            )
            for asset in assets:
                data = {
                    key: getattr(asset, key)
                    for key in (
                        "name",
                        "description",
                        "git_path",
                        "user_id",
                        "bolt_id",
                        "skill_uuid",
                        "status",
                        "version",
                        "offline_at",
                    )
                }
                data["id"] = str(asset.id)
                data["has_published_version"] = int(asset.id) in published_ids
                if not direct_only:
                    try:
                        data["mcp_codes"] = tuple(
                            sorted(skill_projection_mcp_dependency_codes(session, asset))
                        )
                        data["resolution_error"] = None
                    except (TypeError, ValueError):
                        data["mcp_codes"] = ()
                        data["resolution_error"] = "SKILL_MCP_METADATA_UNAVAILABLE"
                skills.append(data)
            hidden: set[tuple[int, int]] = set()
            visible_sets = []
            for item in sets:
                if item.is_default:
                    resolved, skipped = effective_default_members(item.skill_references, skills)
                    hidden_ids = {
                        raw_id for raw_id in item.skill_ids
                        if item.is_platform_default and not eligibility.allows_member(raw_id, resolved)
                    }
                    hidden.update((item.id, raw_id) for raw_id in hidden_ids)
                    if hidden_ids:
                        item = replace(
                            item,
                            skill_ids=tuple(raw_id for raw_id in item.skill_ids if raw_id not in hidden_ids),
                            skill_references=tuple(ref for ref in item.skill_references if ref[0] not in hidden_ids),
                        )
                    for raw_id, reason in skipped.items():
                        logger.info("default_member_skipped set_id=%s raw_skill_id=%s reason=%s", item.id, raw_id, reason)
                visible_sets.append(item)
            references_by_id = {} if direct_only else self._apply_reference_sets(session, assets)
            installed_clis: frozenset[str] = frozenset()
            cli_exclusions: frozenset[tuple[int, str]] = frozenset()
            cli_claims: frozenset[tuple[int, str]] = frozenset()
            if not direct_only:
                bot = find_capability_bot(session, bot_id=scope.bot_id, entity_id=scope.owner_id)
                installed_clis, cli_exclusions, cli_claims = self._apply_cli_facts(
                    session, scope, defaults, int(bot.id) if bot is not None else None,
                )
            return SkillSetApplySnapshot(
                scope,
                tuple(visible_sets),
                frozenset(
                    key
                    for key in default_exclusions.all_skill_exclusions(
                        session, bot_id=scope.bot_id, owner_id=scope.owner_id
                    )
                    if key[0] in defaults
                ),
                frozenset(
                    key
                    for key in default_exclusions.all_mcp_exclusions(
                        session, bot_id=scope.bot_id, owner_id=scope.owner_id
                    )
                    if key[0] in defaults
                ) if not direct_only else frozenset(),
                frozenset(installed),
                frozenset(
                    self._mcp_installations(session, scope.bot_id, scope.owner_id)
                ) if not direct_only else frozenset(),
                platform_default_codes,
                tuple(skills),
                bot_mcp_configs.get_all(
                    session, bot_id=scope.bot_id, owner_id=scope.owner_id, env=scope.env
                ) if not direct_only else {},
                frozenset(sid for sid, refs in references_by_id.items() if refs),
                {
                    int(asset.id): references_by_id[int(asset.id)]
                    for asset in assets
                    if str(asset.git_path or "").startswith("local://")
                } if not direct_only else {},
                skill_installations.sources(
                    session, bot_id=scope.bot_id, owner_id=scope.owner_id, env=scope.env
                ),
                installed_cli_codes=installed_clis,
                cli_exclusions=cli_exclusions,
                ordinary_cli_claims=cli_claims,
                hidden_default_skills=frozenset(hidden),
            )

    def replace_apply_skill_sets(
        self,
        *,
        scope: BotCapabilityScope,
        sets: tuple[ResolvedSkillSetWrite, ...],
        remove_names: tuple[str, ...],
        default_change: DefaultExclusionChange,
        platform_default_codes: frozenset[str],
        mcp_catalog_entries: Mapping[str, Mapping[str, Any]],
        direct_clis: frozenset[str] | None = None,
        cli_signal: Callable[[Session], None] | None = None,
        cli_online: bool = True,
    ) -> DesiredStateMutation:
        require_apply_scope(scope)
        names = [target.name for target in sets]
        if "default" in names or "default" in remove_names:
            raise SkillSetControlPlaneConflictError("SKILL_SET_NAME_RESERVED")
        if len(names) != len(set(names)) or set(names) & set(remove_names):
            raise SkillSetControlPlaneConflictError("SKILL_SET_NAME_CONFLICT")
        with self._skill_mutation_session() as session:
            locked_bot = require_locked_capability_bot(
                session, bot_id=scope.bot_id, entity_id=scope.owner_id,
            )
            has_cli_members = any(target.cli_codes for target in sets)
            if direct_clis is not None or has_cli_members:
                if locked_bot.active_engine != scope.engine_type:
                    raise SkillSetControlPlaneConflictError("CAPABILITY_SCOPE_CHANGED")
                if scope.platform_default_clis or direct_clis or has_cli_members:
                    if frozenset(default_cli_items(locked_bot.to_dict())) != scope.platform_default_clis:
                        raise SkillSetControlPlaneConflictError("DEFAULT_CLI_POLICY_CHANGED")
            eligibility = self._locked_default_skill_eligibility(
                session, bot_id=scope.bot_id, owner_id=scope.owner_id, env=scope.env,
            )
            rows = self._bot_sets(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                engine_type=scope.engine_type,
                default_engine_types=scope.default_engine_types,
                locked=True,
            )
            self._lock_default_candidates(session, rows)
            old = self._snapshot(
                session, scope.bot_id, scope.owner_id, engine_type=scope.engine_type
            )
            facts = self._apply_facts(session, rows)
            defaults = {item.id for item in facts if item.is_default}
            if any(
                key[0] not in defaults
                for keys in (
                    default_change.add_skills,
                    default_change.remove_skills,
                    default_change.add_mcps,
                    default_change.remove_mcps,
                    default_change.add_clis,
                    default_change.remove_clis,
                )
                for key in keys
            ):
                raise SkillSetControlPlaneConflictError(
                    "DEFAULT_SKILL_SET_SCOPE_CHANGED"
                )
            if eligibility.snapshot.rules:
                edits = default_change.add_skills | default_change.remove_skills
                for item in facts:
                    raw_ids = {raw_id for set_id, raw_id in edits if set_id == item.id}
                    if not item.is_platform_default or not raw_ids:
                        continue
                    resolved, _ = resolved_default_members(self._scope, session, skill_set_id=item.id)
                    if any(
                        not eligibility.allows_member(raw_id, resolved)
                        for raw_id in raw_ids
                    ):
                        raise SkillSetControlPlaneConflictError("DEFAULT_SKILL_OWNER_NOT_ALLOWED")
            skill_exclusions = (
                old.skill_exclusions | default_change.add_skills
            ) - default_change.remove_skills
            mcp_exclusions = (
                old.mcp_exclusions | default_change.add_mcps
            ) - default_change.remove_mcps
            installed_clis, old_cli_exclusions, cli_claims = self._apply_cli_facts(session, scope, defaults, int(locked_bot.id))
            cli_exclusions = (old_cli_exclusions | default_change.add_clis) - default_change.remove_clis
            current_direct_clis = installed_clis - {code for _, code in cli_claims}
            target_direct_clis = current_direct_clis if direct_clis is None else direct_clis
            before_default_clis = default_cli_supply(scope, old_cli_exclusions)
            after_default_clis = default_cli_supply(scope, cli_exclusions)
            self._require_apply_direct_cli_claims(direct_clis, cli_claims, sets)
            validate_cli_targets(
                sets, facts, cli_claims, current_direct_clis, target_direct_clis,
                before_default_clis, after_default_clis,
            )
            ordinary = {str(row.name): row for row in rows if not row.is_default}
            if len(ordinary) != len([row for row in rows if not row.is_default]):
                raise SkillSetControlPlaneConflictError("SKILL_SET_NAME_CONFLICT")
            before_skills, before_mcps = self._apply_supply(
                session,
                scope,
                facts,
                old.skill_exclusions,
                old.mcp_exclusions,
                platform_default_codes,
                eligibility=eligibility,
                allow_unavailable=True,
            )
            # A Default membership alone cannot claim an existing Direct or
            # unknown-source installation for later removal.
            for skill_id, (kind, set_id) in list(before_skills.items()):
                if kind == SkillInstallationSourceKind.DEFAULT and skill_id in old.installations:
                    source = old.installation_sources.get(skill_id)
                    if source != (SkillInstallationSourceKind.DEFAULT.value, set_id):
                        del before_skills[skill_id]
            # Unavailable members may no longer resolve. Only recorded Set
            # ownership confirms that their installations belong to this scope.
            active_set_ids = {item.id for item in facts if item.is_active}
            for skill_id, (kind, set_id) in old.installation_sources.items():
                if kind in (
                    SkillInstallationSourceKind.DEFAULT,
                    SkillInstallationSourceKind.SKILL_SET,
                ) and set_id in active_set_ids:
                    before_skills[skill_id] = (SkillInstallationSourceKind(kind), set_id)
            self._validate_default_restore(
                session,
                scope,
                facts,
                old,
                default_change,
                before_skills,
                before_mcps,
                platform_default_codes,
                eligibility,
            )
            desired_skill_identities: dict[int, str | int] = {}
            default_ids: set[int] = set()
            for item in facts:
                if item.is_default:
                    default_ids.update(set_member_skill_ids(
                        self._scope, session, skill_set_id=item.id,
                        excluded_raw_ids=frozenset(raw for sid, raw in skill_exclusions if sid == item.id),
                        eligibility=eligibility,
                    ))
            default_uuids = {row[0] for row in self._scope(session.query(Skill.skill_uuid), Skill).filter(
                Skill.id.in_(default_ids), Skill.git_path.like("center://%"), Skill.skill_uuid.isnot(None)
            ).all()} if default_ids else set()
            # Check current ownership before deleting omitted Sets: Replace is not a transfer.
            for target in sets:
                own_id = (
                    int(ordinary[target.name].id) if target.name in ordinary else None
                )
                for skill_id in target.skill_ids:
                    skill = (
                        self._scope(session.query(Skill), Skill)
                        .filter(Skill.id == skill_id)
                        .with_for_update()
                        .one_or_none()
                    )
                    if skill is None or (
                        str(skill.git_path or "").startswith("local://")
                        and (
                            skill.user_id != scope.owner_id
                            or skill.bolt_id != scope.bot_id
                        )
                    ):
                        raise SkillSetControlPlaneNotFoundError()
                    require_skill_online(skill)
                    desired_skill_identities[skill_id] = (
                        center_membership_skill_uuid(skill) or skill_id
                    )
                    conflict = any(
                        item.id != own_id
                        and (
                            skill_id in default_ids
                            or (desired_skill_identities[skill_id] in default_uuids)
                            if item.is_default
                            else self._apply_set_owns_skill(item, skill, skill_exclusions)
                        )
                        for item in facts
                    )
                    require_can_join_set(
                        is_directly_active=(
                            old.installation_sources.get(skill_id, (None, None))[0]
                            == SkillInstallationSourceKind.DIRECT
                            or (skill_id in old.installations and skill_id not in before_skills and not conflict)
                        ),
                        is_in_another_set=conflict,
                    )
                for code in target.mcp_codes:
                    conflict = any(
                        item.id != own_id
                        and code in item.mcp_codes
                        and (
                            not item.is_default or (item.id, code) not in mcp_exclusions
                        )
                        for item in facts
                    )
                    policy = code in platform_default_codes and not any(
                        (set_id, code) in mcp_exclusions for set_id in defaults
                    )
                    if policy:
                        raise SkillSetControlPlaneConflictError(
                            "RESOURCE_MANAGED_BY_PLATFORM_POLICY"
                        )
                    require_can_join_set(
                        is_directly_active=code in old.mcp_installations
                        and code not in before_mcps,
                        is_in_another_set=conflict,
                    )
            direct_ids = {skill_id for skill_id, (kind, _) in old.installation_sources.items()
                          if kind == SkillInstallationSourceKind.DIRECT}
            if default_ids & direct_ids:
                raise SkillSetControlPlaneConflictError("RESOURCE_DIRECT_ACTIVE")
            if default_uuids and direct_ids and self._scope(session.query(Skill.id), Skill).filter(
                Skill.id.in_(direct_ids), Skill.git_path.like("center://%"),
                Skill.skill_uuid.in_(default_uuids),
            ).first():
                raise SkillSetControlPlaneConflictError("RESOURCE_DIRECT_ACTIVE")
            default_assets = self._scope(session.query(Skill), Skill).filter(
                Skill.id.in_(default_ids)
            ).order_by(Skill.id).with_for_update().all()
            default_claimed = next(
                (
                    (item, skill)
                    for item in facts if not item.is_default
                    for skill in default_assets
                    if self._apply_set_owns_skill(item, skill, skill_exclusions)
                ),
                None,
            )
            if default_claimed is not None:
                item, skill = default_claimed
                logger.warning(
                    "[skill_center] RAISK default membership conflict: bot_id=%s "
                    "owner_id=%s conflicting_set_id=%s conflicting_set_name=%s "
                    "skill_id=%s skill_uuid=%s",
                    scope.bot_id,
                    scope.owner_id,
                    item.id,
                    item.name,
                    skill.id,
                    skill.skill_uuid,
                )
                raise SkillSetControlPlaneConflictError("RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET")
            # Internal target duplicates have no old row to expose an ownership collision.
            for attr in ("skill_ids", "mcp_codes"):
                members = [
                    member for target in sets for member in getattr(target, attr)
                ]
                if len(members) != len(set(members)):
                    duplicated = sorted(
                        {m for m in members if members.count(m) > 1},
                        key=str,
                    )
                    holder_names = [
                        target.name
                        for target in sets
                        if set(getattr(target, attr)) & set(duplicated)
                    ]
                    logger.warning(
                        "[skill_center] RAISK duplicate members in apply targets: "
                        "bot_id=%s owner_id=%s attr=%s duplicated=%s holder_sets=%s",
                        scope.bot_id,
                        scope.owner_id,
                        attr,
                        duplicated,
                        holder_names,
                    )
                    raise SkillSetControlPlaneConflictError(
                        "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET"
                    )
            exclusion_changed, default_removed = self._apply_exclusion_changes(
                session, scope, default_change
            )
            change_cli_exclusions(session, scope, old_cli_exclusions, cli_exclusions)
            cli_exclusions_changed = old_cli_exclusions != cli_exclusions
            created, updated, unchanged, removed = [], [], [], []
            for target in sets:
                row = ordinary.get(target.name)
                if row is None:
                    row = SkillSet(
                        name=target.name,
                        description=target.description,
                        user_id=scope.owner_id,
                        bolt_id=scope.bot_id,
                        engine_type=scope.engine_type,
                        is_default=False,
                        is_builtin=False,
                        is_active=target.is_active,
                        env=scope.env,
                        avernet_tenant=scope.tenant,
                    )
                    session.add(row)
                    session.flush()
                    created.append(target.name)
                    member_changed = True
                    cli_members_changed = bool(target.cli_codes)
                else:
                    fact = next(item for item in facts if item.id == row.id)
                    # Historical raw keys can collide with a different current
                    # asset; a Center membership is identified by its UUID.
                    member_changed = {
                        uuid or skill_id for skill_id, uuid in fact.skill_references
                    } != {
                        desired_skill_identities[skill_id] for skill_id in target.skill_ids
                    } or set(fact.mcp_codes) != set(target.mcp_codes)
                    cli_members_changed = set(fact.cli_codes) != set(target.cli_codes)
                    changed = (
                        member_changed
                        or cli_members_changed
                        or row.description != target.description
                        or bool(row.is_active) != target.is_active
                    )
                    (updated if changed else unchanged).append(target.name)
                    if changed:
                        row.description, row.is_active = (
                            target.description,
                            target.is_active,
                        )
                if member_changed:
                    self._replace_apply_members(
                        session, scope, row, target, mcp_catalog_entries
                    )
                if cli_members_changed:
                    replace_cli_members(session, scope, int(row.id), target.cli_codes)
            for name in remove_names:
                if name in ordinary:
                    cli_members(session, int(ordinary[name].id)).delete(synchronize_session=False)
                    session.delete(ordinary[name])
                    removed.append(name)
            session.flush()
            final_rows = self._bot_sets(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                engine_type=scope.engine_type,
                default_engine_types=scope.default_engine_types,
            )
            final = self._apply_facts(session, final_rows)
            old_set_clis = {code for item in facts if not item.is_default for code in item.cli_codes}
            active_set_clis = {
                code for item in final if not item.is_default and item.is_active for code in item.cli_codes
            }
            final_clis = (
                (installed_clis - old_set_clis - current_direct_clis)
                | target_direct_clis
                | active_set_clis
            )
            cli_actions = cli_delivery_delta(
                installed_clis | before_default_clis, final_clis | after_default_clis,
            )
            before_sets = {item.name: (item.is_active, item.cli_codes) for item in facts if item.cli_codes and not item.is_default}
            after_sets = {item.name: (item.is_active, item.cli_codes) for item in final if item.cli_codes and not item.is_default}
            if not cli_online and (cli_actions or before_sets != after_sets or old_cli_exclusions != cli_exclusions):
                raise AcliBotNotRunningError("not_running", "the bot has no running container")
            stage_cli_deliveries(session, int(locked_bot.id), cli_actions, cli_signal)
            active_skills, active_mcps = self._apply_supply(
                session,
                scope,
                final,
                skill_exclusions,
                mcp_exclusions,
                platform_default_codes,
                eligibility=eligibility,
            )
            self._require_unique_runtime_names(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                candidate_ids=set(active_skills),
                eligibility=eligibility,
                retired_ids=set(before_skills) - set(active_skills),
                engine_type=scope.engine_type,
                default_engine_types=scope.default_engine_types,
            )
            affected_mcps = set(before_mcps) | set(active_mcps)
            for skill_id in set(before_skills) | set(active_skills):
                skill = (
                    self._scope(session.query(Skill), Skill)
                    .filter(Skill.id == skill_id)
                    .one_or_none()
                )
                try:
                    affected_mcps.update(
                        skill_projection_mcp_dependency_codes(
                            session,
                            skill,
                            allow_unresolvable_center=skill_id not in active_skills,
                        )
                    )
                except (TypeError, ValueError):
                    if skill_id in active_skills:
                        raise
            default_skill_ids = {
                sid
                for sid, (kind, _) in active_skills.items()
                if kind is SkillInstallationSourceKind.DEFAULT
            }
            default_mcp_codes = {
                code
                for item in final
                if item.is_default and item.is_active
                for code in set(item.mcp_codes) | platform_default_codes
                if (item.id, code) not in mcp_exclusions
            }
            install_changed, default_install_changed = self._apply_installations(
                session,
                scope,
                before_skills,
                before_mcps,
                active_skills,
                active_mcps,
                default_skill_ids,
                default_mcp_codes,
            )
            return DesiredStateMutation(
                {},
                bool(
                    created
                    or updated
                    or removed
                    or exclusion_changed
                    or install_changed
                    or cli_exclusions_changed
                    or installed_clis != final_clis
                ),
                old,
                details=dict(
                    created=tuple(created),
                    updated=tuple(updated),
                    unchanged=tuple(unchanged),
                    removed=tuple(removed),
                    default_changed=exclusion_changed or default_install_changed or cli_exclusions_changed,
                    default_removed=default_removed or bool(default_change.add_clis & (cli_exclusions - old_cli_exclusions)),
                    added_clis=tuple(sorted(target_direct_clis - current_direct_clis)),
                    removed_clis=tuple(sorted(current_direct_clis - target_direct_clis)),
                ),
                mcp_codes=frozenset(affected_mcps),
                cli_actions=cli_actions,
            )

    @staticmethod
    def _apply_set_owns_skill(fact, skill, skill_exclusions):
        """Filter raw Default exclusions before comparing stable membership identity."""
        target_uuid = center_membership_skill_uuid(skill)
        references = dict(fact.skill_references)
        for raw_id in fact.skill_ids:
            if fact.is_default and (fact.id, raw_id) in skill_exclusions:
                continue
            uuid = references.get(raw_id)
            if target_uuid is None and raw_id == int(skill.id):
                return True
            if uuid:
                if uuid == target_uuid:
                    return True
            elif raw_id == int(skill.id):
                return True
        return False

    def _apply_supply(
        self,
        session,
        scope,
        facts,
        skill_exclusions,
        mcp_exclusions,
        policy,
        *,
        eligibility: DefaultSkillEligibility,
        allow_unavailable=False,
    ):
        skills, mcps = {}, set()
        for item in facts:
            if not item.is_active:
                continue
            excluded = (
                {member for set_id, member in skill_exclusions if set_id == item.id}
                if item.is_default
                else set()
            )
            # Closing a Default uses raw members and tolerates unavailable identities.
            if set(item.skill_ids) <= excluded:
                ids = set()
            else:
                try:
                    ids = set_member_skill_ids(
                        self._scope,
                        session,
                        skill_set_id=item.id,
                        excluded_raw_ids=frozenset(excluded),
                        eligibility=eligibility,
                    )
                except SkillSetControlPlaneConflictError as error:
                    if (
                        not allow_unavailable
                        or str(error) != "CENTER_MEMBERSHIP_IDENTITY_MISSING"
                    ):
                        raise
                    # Raw aliases do not establish ownership of an installation.
                    ids = set()
                if not allow_unavailable:
                    resolved = {}
                    center_uuids = set()
                    for skill_id in sorted(ids):
                        skill = (
                            self._scope(session.query(Skill), Skill)
                            .filter(Skill.id == skill_id)
                            .with_for_update()
                            .one_or_none()
                        )
                        if skill is None:
                            raise SkillSetControlPlaneNotFoundError()
                        require_skill_online(skill)
                        uuid = center_membership_skill_uuid(skill)
                        if uuid:
                            center_uuids.add(uuid)
                        skill_projection_mcp_dependency_codes(session, skill)
                        resolved[skill_id] = skill
                    references = dict(item.skill_references)
                    for raw_id in (() if item.is_default else set(item.skill_ids) - excluded):
                        raw = resolved.get(raw_id)
                        if raw is not None and not str(raw.git_path or "").startswith(
                            "center://"
                        ):
                            continue
                        if (
                            not references.get(raw_id)
                            or references[raw_id] not in center_uuids
                        ):
                            raise SkillSetControlPlaneNotFoundError()
            for skill_id in ids:
                skills[skill_id] = (
                    SkillInstallationSourceKind.DEFAULT
                    if item.is_default
                    else SkillInstallationSourceKind.SKILL_SET,
                    item.id,
                )
            mcps.update(
                code
                for code in item.mcp_codes
                if not item.is_default or (item.id, code) not in mcp_exclusions
            )
            if item.is_default:
                mcps.update(
                    code for code in policy if (item.id, code) not in mcp_exclusions
                )
        return skills, mcps

    def _apply_exclusion_changes(self, session, scope, change):
        changed, removed = False, False
        for attr, operation, member_key in (
            ("add_skills", default_exclusions.exclude_skill, "skill_id"),
            ("remove_skills", default_exclusions.unexclude_skill, "skill_id"),
            ("add_mcps", default_exclusions.exclude_mcp, "server_code"),
            ("remove_mcps", default_exclusions.unexclude_mcp, "server_code"),
        ):
            for set_id, member in sorted(getattr(change, attr)):
                wrote = operation(
                    session,
                    bot_id=scope.bot_id,
                    owner_id=scope.owner_id,
                    set_id=set_id,
                    **{member_key: member},
                )
                changed = changed or wrote
                removed = removed or (wrote and attr.startswith("add_"))
        return changed, removed

    def _replace_apply_members(self, session, scope, row, target, mcp_catalog_entries):
        self._scope(session.query(SkillSetSkill), SkillSetSkill).filter(
            SkillSetSkill.skill_set_id == row.id
        ).delete(synchronize_session=False)
        existing_mcps = {
            member.server_code: member
            for member in self._scope(
                session.query(SkillSetMCPServer), SkillSetMCPServer
            )
            .filter(SkillSetMCPServer.skill_set_id == row.id)
            .all()
        }
        for code, member in existing_mcps.items():
            if code not in target.mcp_codes:
                session.delete(member)
        for skill_id in sorted(set(target.skill_ids)):
            skill = (
                self._scope(session.query(Skill), Skill)
                .filter(Skill.id == skill_id)
                .one()
            )
            session.add(
                SkillSetSkill(
                    skill_set_id=row.id,
                    skill_id=skill_id,
                    skill_uuid=center_membership_skill_uuid(skill),
                    user_id=scope.owner_id,
                    env=scope.env,
                    avernet_tenant=scope.tenant,
                )
            )
        for code in sorted(set(target.mcp_codes) - existing_mcps.keys()):
            catalog = mcp_catalog_entries[code]
            session.add(
                SkillSetMCPServer(
                    skill_set_id=row.id,
                    server_code=code,
                    name=catalog["name"],
                    description=catalog.get("description"),
                    icon=catalog.get("icon"),
                    user_id=scope.owner_id,
                    env=scope.env,
                    avernet_tenant=scope.tenant,
                )
            )

    def _validate_default_restore(
        self, session, scope, facts, old, change, before_skills, before_mcps, policy, eligibility: DefaultSkillEligibility
    ):
        for set_id, raw_id in change.remove_skills & old.skill_exclusions:
            fact = next(item for item in facts if item.id == set_id)
            if raw_id not in fact.skill_ids:
                continue  # Removing a stale exclusion does not restore a member.
            excluded = frozenset(
                member
                for current_set, member in old.skill_exclusions
                if current_set == set_id
            )
            before = set_member_skill_ids(
                self._scope,
                session,
                skill_set_id=set_id,
                excluded_raw_ids=excluded,
            )
            after = set_member_skill_ids(
                self._scope,
                session,
                skill_set_id=set_id,
                excluded_raw_ids=excluded - {raw_id},
            )
            for skill_id in sorted(after - before):
                if fact.is_platform_default and not eligibility.is_allowed(skill_id):
                    raise SkillSetControlPlaneConflictError("DEFAULT_SKILL_OWNER_NOT_ALLOWED")
                skill = (
                    self._scope(session.query(Skill), Skill)
                    .filter(Skill.id == skill_id)
                    .with_for_update()
                    .one_or_none()
                )
                if skill is None:
                    raise SkillSetControlPlaneNotFoundError()
                ordinary = any(
                    not item.is_default
                    and self._apply_set_owns_skill(item, skill, old.skill_exclusions)
                    for item in facts
                )
                require_can_join_set(
                    is_directly_active=skill_id in old.installations
                    and skill_id not in before_skills,
                    is_in_another_set=ordinary,
                )
                require_skill_online(skill)
                center_membership_skill_uuid(skill)
                skill_projection_mcp_dependency_codes(session, skill)
        for set_id, code in change.remove_mcps & old.mcp_exclusions:
            fact = next(item for item in facts if item.id == set_id)
            if code not in set(fact.mcp_codes) | set(policy):
                continue
            require_can_join_set(
                is_directly_active=code in old.mcp_installations
                and code not in before_mcps,
                is_in_another_set=any(
                    not item.is_default and code in item.mcp_codes for item in facts
                ),
            )

    def _apply_installations(
        self,
        session,
        scope,
        before_skills,
        before_mcps,
        active_skills,
        active_mcps,
        default_skill_ids,
        default_mcp_codes,
    ):
        changed, default_changed = False, False
        for skill_id, (kind, set_id) in active_skills.items():
            wrote = skill_installations.install(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                env=scope.env,
                skill_id=skill_id,
                source_kind=kind,
                source_set_id=set_id,
            )
            changed = changed or wrote
            default_changed = default_changed or (
                wrote and skill_id in default_skill_ids
            )
        changed = (
            bool(
                skill_installations.uninstall(
                    session,
                    bot_id=scope.bot_id,
                    owner_id=scope.owner_id,
                    env=scope.env,
                    skill_ids=set(before_skills) - set(active_skills),
                )
            )
            or changed
        )
        for code in active_mcps:
            wrote = mcp_installations.install(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                env=scope.env,
                server_code=code,
            )
            changed = changed or wrote
            default_changed = default_changed or (wrote and code in default_mcp_codes)
        changed = (
            bool(
                mcp_installations.uninstall(
                    session,
                    bot_id=scope.bot_id,
                    owner_id=scope.owner_id,
                    env=scope.env,
                    server_codes=set(before_mcps) - set(active_mcps),
                )
            )
            or changed
        )
        return changed, default_changed
