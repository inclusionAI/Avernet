"""Default-Set exclusion UoW commands for the control plane (spec E.11).

The skill pair lives here; the MCP twins live with the other MCP commands in
``mcp_skill_set_control_plane``. Both address a Default Set only and commit
the exclusion row together with the member's Installation delta.
"""

from __future__ import annotations

from agentclaw.community.core.skill_center.errors import SkillSetConflictContext, ConflictingSkillSet

from agentclaw.community.core.skill_center.default_skill_allowlist import DefaultSkillEligibility, is_platform_default
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import lock_bot_capabilities

from agentclaw.community.core.models.skill import Skill, SkillSet
from agentclaw.community.core.repository.implementations.skill_center.bot_skillset_installations import (
    center_membership_skill_uuid,
    set_member_skill_ids,
    resolved_default_members,
)
from agentclaw.community.core.repository.implementations.skill_center.skill_mcp_dependencies import (
    skill_projection_mcp_dependency_codes,
)
from agentclaw.community.core.repository.implementations.skill_center.skill_set_projection import (
    skill_set_item as _item,
)
from agentclaw.community.core.repository.implementations.skill_center.tables import (
    default_exclusions,
    skill_installations,
)
from agentclaw.community.core.repository.capability_desired_state_types import (
    DesiredStateMutation,
)
from agentclaw.community.core.skill_center.errors import (
    SkillSetControlPlaneConflictError,
    SkillSetControlPlaneNotFoundError,
)
from agentclaw.community.core.skill_center.offline_policy import require_skill_online
from agentclaw.community.core.skill_center.policies.capability_ownership import require_can_join_set
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.models.skill_installation_source import SkillInstallationSourceKind


class DefaultExclusionCommands:
    """Mixed into the control-plane repository; uses its ``_db``, ``_scope``,
    ``_set``, ``_snapshot`` and ``_require_unique_runtime_names``."""

    def _skill_mcp_codes(
        self,
        session,
        skill_id: str,
        *,
        allow_unresolvable_center: bool = False,
    ) -> frozenset[str]:
        """The MCP dependencies the excluded/restored member carries.

        Exclusion is the Default Set's per-Bot deactivation, so it moves this
        member's MCP dependencies in or out of the projected set exactly as an
        ordinary add/remove does — and the command has to name them to scope
        its projection.
        """
        return skill_projection_mcp_dependency_codes(
            session,
            self._scope(session.query(Skill), Skill)
            .filter(Skill.id == int(skill_id))
            .with_for_update()
            .one_or_none(),
            allow_unresolvable_center=allow_unresolvable_center,
        )

    def exclude_default_skill(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """The Default Set's per-Bot deactivation of one member (spec E.11).

        Commit the exclusion and retire the Default's installation when no
        other applicable active Set supplies the Skill.
        """
        with self._skill_mutation_session() as session:
            lock_bot_capabilities(session, bot_id=bot_id, entity_id=owner_id)
            eligibility = self._locked_default_skill_eligibility(
                session, bot_id=bot_id, owner_id=owner_id, env=get_current_env(),
            )
            default_exclusions.lock_skill_exclusions(
                session, bot_id=bot_id, owner_id=owner_id,
                skill_id=int(skill_id) if str(skill_id).isdecimal() else -1,
            )
            row = self._default_set(
                session, bot_id=bot_id, owner_id=owner_id, set_id=set_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            # Only a member can be excluded: a stray id must not leave a
            # dangling row behind (it would pre-exclude the skill if the
            # platform ever adds it) nor report an immutable membership as
            # changed. ``_teardown_ids`` is deliberately wider than the
            # resolved members — an OFFLINE ``center://`` member still holds
            # an Installation row this command is the only way to retire.
            if (
                not str(skill_id).isdecimal()
                or int(skill_id) not in self._teardown_ids(session, {int(row.id)})
            ):
                return DesiredStateMutation(_item(row), False, old)
            platform_default = is_platform_default(row.is_default, row.user_id, row.bolt_id)
            if platform_default:
                resolved, _ = resolved_default_members(self._scope, session, skill_set_id=int(row.id))
                if not eligibility.allows_member(int(skill_id), resolved):
                    return DesiredStateMutation(_item(row), False, old)
            created = default_exclusions.exclude_skill(
                session, bot_id=bot_id, owner_id=owner_id,
                set_id=int(row.id), skill_id=int(skill_id),
            )
            if not created:
                return DesiredStateMutation(_item(row), False, old)
            released = self._skill_mcp_codes(
                session, skill_id, allow_unresolvable_center=True
            )
            skill_key = int(skill_id)
            source = old.installation_sources.get(skill_key)
            # Bot-owned Defaults predate provenance. Keep their explicit
            # opt-out behavior for historical rows with no recorded source.
            legacy_installation = (
                not platform_default and source is None and skill_key in old.installations
            )
            if legacy_installation or source == (SkillInstallationSourceKind.DEFAULT, int(row.id)):
                other_sets = [
                    candidate for candidate in self._bot_sets(
                        session, bot_id=bot_id, owner_id=owner_id, engine_type=engine_type,
                        default_engine_types=default_engine_types,
                    )
                    if candidate.id != row.id
                ]
                if not self._has_active_skill_set_claim(
                    session, bot_sets=other_sets, skill_id=skill_key, bot_id=bot_id,
                    owner_id=owner_id, eligibility=eligibility, source=source,
                ):
                    skill_installations.uninstall(
                        session, bot_id=bot_id, owner_id=owner_id,
                        env=get_current_env(), skill_ids={skill_key},
                    )
            session.flush()
            return DesiredStateMutation(
                _item(row), True, old, mcp_codes=released
            )

    def unexclude_default_skill(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """Remove the exclusion; the member's Installation row comes back with
        it — a Default Set is always active."""
        with self._skill_mutation_session() as session:
            lock_bot_capabilities(session, bot_id=bot_id, entity_id=owner_id)
            eligibility = self._locked_default_skill_eligibility(
                session, bot_id=bot_id, owner_id=owner_id, env=get_current_env(),
            )
            excluded_default_ids = default_exclusions.lock_skill_exclusions(
                session, bot_id=bot_id, owner_id=owner_id,
                skill_id=int(skill_id) if str(skill_id).isdecimal() else -1,
            )
            row = self._default_set(
                session, bot_id=bot_id, owner_id=owner_id, set_id=set_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            if not str(skill_id).isdecimal():
                return DesiredStateMutation(_item(row), False, old)
            skill = (
                self._scope(session.query(Skill), Skill)
                .filter(Skill.id == int(skill_id))
                .with_for_update()
                .one_or_none()
            )
            if skill is None:
                raise SkillSetControlPlaneNotFoundError()
            if eligibility.snapshot.rules and is_platform_default(row.is_default, row.user_id, row.bolt_id):
                resolved, _ = resolved_default_members(self._scope, session, skill_set_id=int(row.id))
                if not eligibility.allows_member(int(skill_id), resolved):
                    raise SkillSetControlPlaneConflictError("DEFAULT_SKILL_OWNER_NOT_ALLOWED")
            require_skill_online(skill)
            membership_skill_uuid = center_membership_skill_uuid(skill)
            member_ids = set_member_skill_ids(
                self._scope, session, skill_set_id=int(row.id)
            )
            if int(row.id) in excluded_default_ids and int(skill_id) in member_ids:
                context_sets = self._bot_sets(
                        session, bot_id=bot_id, owner_id=owner_id,
                        engine_type=engine_type, default_engine_types=default_engine_types,
                    )
                active_set_claim = self._has_active_skill_set_claim(
                    session,
                    bot_sets=context_sets,
                    skill_id=int(skill_id), bot_id=bot_id, owner_id=owner_id,
                    eligibility=eligibility, source=old.installation_sources.get(int(skill_id)),
                )
                require_can_join_set(
                    is_directly_active=(
                        int(skill_id) in old.installations and not active_set_claim
                    ),
                    is_in_another_set=any(
                        member[0] == int(skill_id)
                        or (
                            membership_skill_uuid is not None
                            and member[2] == membership_skill_uuid
                        )
                        for members in old.memberships.values()
                        for member in members
                    ),
                    conflict_context=SkillSetConflictContext(
                        bot_id, "skill", str(skill.id), skill.skill_uuid, skill.name,
                        tuple(ConflictingSkillSet(int(item.id), item.name) for item in context_sets
                              if any(member[0] == int(skill_id) or (membership_skill_uuid is not None and member[2] == membership_skill_uuid) for member in old.memberships.get(int(item.id), ()))),
                    ),
                )
            removed = default_exclusions.unexclude_skill(
                session, bot_id=bot_id, owner_id=owner_id,
                set_id=int(row.id), skill_id=int(skill_id),
            )
            if not removed:
                return DesiredStateMutation(_item(row), False, old)
            claimed: frozenset[str] = frozenset()
            if int(skill_id) in member_ids:
                self._require_unique_runtime_names(
                    session, bot_id=bot_id, owner_id=owner_id,
                    candidate_ids={int(skill_id)},
                    eligibility=eligibility,
                    engine_type=engine_type, default_engine_types=default_engine_types,
                )
                skill_installations.install(
                    session, bot_id=bot_id, owner_id=owner_id,
                    env=get_current_env(), skill_id=int(skill_id),
                    source_kind=SkillInstallationSourceKind.DEFAULT, source_set_id=int(row.id),
                )
                # Only a restored *member* re-enters the projection; lifting a
                # stale exclusion on a non-member claims nothing.
                claimed = self._skill_mcp_codes(session, skill_id)
            session.flush()
            return DesiredStateMutation(
                _item(row), True, old, mcp_codes=claimed
            )

    def excluded_default_skill_ids(
        self, *, bot_id: str, owner_id: str, set_id: str
    ) -> set[int]:
        """The owner's Skill exclusions from one Default Set."""
        with self._db.orm_session() as session:
            return default_exclusions.excluded_skill_ids(
                session, bot_id=bot_id, owner_id=owner_id, set_id=int(set_id)
            )

    def _default_set(
        self,
        session,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        engine_type: str | None,
        default_engine_types: tuple[str, ...] | None,
    ) -> SkillSet:
        """Resolve and lock the addressed Set; it must be a Default."""
        row = self._set(
            session, bot_id=bot_id, owner_id=owner_id, set_id=set_id,
            engine_type=engine_type, default_engine_types=default_engine_types,
            locked=True,
        )
        if not row.is_default:
            # The exclusion commands address Defaults only; an ordinary Set
            # reaching here is a routing error, not a state conflict.
            raise SkillSetControlPlaneNotFoundError()
        return row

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
                    conflict_context=SkillSetConflictContext(
                        scope.bot_id, "skill", str(skill.id), skill.skill_uuid, skill.name,
                        tuple(ConflictingSkillSet(item.id, item.name) for item in facts
                              if not item.is_default and self._apply_set_owns_skill(item, skill, old.skill_exclusions)),
                    ),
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
                conflict_context=SkillSetConflictContext(
                    scope.bot_id, "mcp", code, code, code,
                    tuple(ConflictingSkillSet(item.id, item.name) for item in facts
                          if not item.is_default and code in item.mcp_codes),
                ),
            )
