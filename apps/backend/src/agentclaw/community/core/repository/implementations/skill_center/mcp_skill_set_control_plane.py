"""MCP-specific transactional commands for the SkillSet control plane."""

from __future__ import annotations

from agentclaw.community.core.skill_center.errors import SkillSetConflictContext, ConflictingSkillSet

from agentclaw.community.core.models.mcp import SkillSetMCPServer
from agentclaw.community.core.repository.implementations.skill_center.bot_skillset_installations import (
    set_member_mcp_codes,
)
from agentclaw.community.core.repository.implementations.skill_center.tables import (
    bot_mcp_configs,
    default_exclusions,
    mcp_installations,
)
from agentclaw.community.core.repository.implementations.skill_center.tables.default_exclusions import (
    excluded_mcp_codes,
)
from agentclaw.community.core.repository.capability_desired_state_types import (
    DesiredStateMutation,
)
from agentclaw.community.core.skill_center.policies.capability_ownership import (
    require_direct_mcp_control_allowed,
    require_can_join_set,
    require_non_platform_mcp,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class McpSkillSetControlPlaneCommands:
    """Cohesive MCP Membership and Direct-Installation UoW commands.

    The host repository supplies the shared Bot/tenant scope, SkillSet lookup,
    snapshot, and transaction boundary helpers.  Keeping MCP operations here
    prevents the SkillSet repository from growing into a mixed resource store.
    """

    def list_mcps(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> list[dict]:
        with self._db.orm_session() as session:
            row = self._set(
                session, bot_id=bot_id, owner_id=owner_id, set_id=set_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            rows = (
                self._scope(session.query(SkillSetMCPServer), SkillSetMCPServer)
                .filter(SkillSetMCPServer.skill_set_id == row.id)
                .order_by(SkillSetMCPServer.server_code)
                .all()
            )
            if row.is_default:
                excluded = excluded_mcp_codes(
                    session, bot_id=bot_id, owner_id=owner_id, set_id=int(row.id)
                )
                rows = [item for item in rows if item.server_code not in excluded]
            return [
                {"id": str(item.id), "server_code": item.server_code, "name": item.name,
                 "description": item.description, "icon": item.icon}
                for item in rows
            ]

    def add_mcp(
        self, *, bot_id: str, owner_id: str, set_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        name: str, description: str | None, icon: str | None,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        with self._skill_mutation_session() as session:
            excluded_default_ids = default_exclusions.lock_mcp_exclusions(
                session, bot_id=bot_id, owner_id=owner_id,
                server_code=server_code,
            )
            row = self._set(session, bot_id=bot_id, owner_id=owner_id, set_id=set_id, engine_type=engine_type, default_engine_types=default_engine_types, locked=True)
            self._ordinary(row)
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            # Resolve all reachable Sets; an excluded Default membership is
            # released only for this ordinary-Set MCP addition.
            bot_sets = self._bot_sets(
                session,
                bot_id=bot_id,
                owner_id=owner_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            reachable_default_ids = {
                int(candidate.id) for candidate in bot_sets if candidate.is_default
            }
            excluded_default_ids &= reachable_default_ids
            if not excluded_default_ids:
                require_non_platform_mcp(
                    server_code=server_code,
                    platform_default_codes=platform_default_codes,
                )
            current = (
                self._scope(session.query(SkillSetMCPServer), SkillSetMCPServer)
                .filter(SkillSetMCPServer.skill_set_id == row.id, SkillSetMCPServer.server_code == server_code)
                .first()
            )
            if current is not None:
                return DesiredStateMutation(self._as_item(row), False, old)
            reachable_ids = {int(candidate.id) for candidate in bot_sets} - {
                int(row.id)
            }
            memberships = (
                self._scope(session.query(SkillSetMCPServer), SkillSetMCPServer)
                .filter(
                    SkillSetMCPServer.skill_set_id.in_(reachable_ids),
                    SkillSetMCPServer.server_code == server_code,
                )
                .all()
                if reachable_ids
                else []
            )
            conflicting_memberships = [
                member for member in memberships
                if int(member.skill_set_id) not in excluded_default_ids
            ]
            # Keep MCP ownership aligned with Skill ownership: an active Set
            # may have materialized this Installation, which is not Direct
            # control merely because the Installation row exists.
            active_set_claim = self._has_active_mcp_set_claim(
                session,
                bot_sets=bot_sets,
                membership_set_ids={int(item.skill_set_id) for item in memberships},
                server_code=server_code,
                bot_id=bot_id,
                owner_id=owner_id,
            )
            require_can_join_set(
                is_directly_active=(
                    server_code in old.mcp_installations
                    and not active_set_claim
                ),
                is_in_another_set=bool(conflicting_memberships),
                conflict_context=SkillSetConflictContext(
                    bot_id, "mcp", server_code, server_code, name,
                    tuple(ConflictingSkillSet(int(item.id), item.name) for item in bot_sets
                          if item.id in {member.skill_set_id for member in conflicting_memberships}),
                ),
            )
            session.add(SkillSetMCPServer(
                skill_set_id=row.id, server_code=server_code, name=name,
                description=description, icon=icon,
                user_id=row.user_id, env=get_current_env(),
                avernet_tenant=get_current_avernet_tenant(),
            ))
            if row.is_active:
                mcp_installations.install(
                    session, bot_id=bot_id, owner_id=owner_id,
                    env=get_current_env(), server_code=server_code,
                )
            session.flush()
            return DesiredStateMutation(
                self._as_item(row), True, old,
                mcp_codes=frozenset({server_code}),
            )

    def remove_mcp(
        self, *, bot_id: str, owner_id: str, set_id: str, server_code: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        with self._skill_mutation_session() as session:
            row = self._set(session, bot_id=bot_id, owner_id=owner_id, set_id=set_id, engine_type=engine_type, default_engine_types=default_engine_types, locked=True)
            self._ordinary(row)
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            membership = (
                self._scope(session.query(SkillSetMCPServer), SkillSetMCPServer)
                .filter(SkillSetMCPServer.skill_set_id == row.id, SkillSetMCPServer.server_code == server_code)
                .first()
            )
            if membership is None:
                return DesiredStateMutation(self._as_item(row), False, old)
            session.delete(membership)
            if row.is_active:
                mcp_installations.uninstall(
                    session, bot_id=bot_id, owner_id=owner_id,
                    env=get_current_env(), server_codes={server_code},
                )
            session.flush()
            return DesiredStateMutation(
                self._as_item(row), True, old,
                mcp_codes=frozenset({server_code}),
            )

    def exclude_default_mcp(
        self, *, bot_id: str, owner_id: str, set_id: str, server_code: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        platform_default_codes: frozenset[str] = frozenset(),
    ) -> DesiredStateMutation:
        """The MCP twin of ``exclude_default_skill``: exclusion row +
        Installation delta in one transaction.

        A Default Set's effective MCP projection has two inputs: the
        association rows this transaction can read, and the platform's
        engine/template default policy — a read-time input the caller resolves
        and passes in as ``platform_default_codes`` (spec A.2 keeps that config
        unmaterialized). A code in neither input is the MCP twin
        of the skill command's never-member gate: refused without writing,
        because a stray code must not leave a dangling row that would
        pre-exclude the server if the platform ever adds it.
        """
        with self._skill_mutation_session() as session:
            default_exclusions.lock_mcp_exclusions(
                session, bot_id=bot_id, owner_id=owner_id,
                server_code=server_code,
            )
            row = self._default_set(
                session, bot_id=bot_id, owner_id=owner_id, set_id=set_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            member_codes = set_member_mcp_codes(
                self._scope, session, skill_set_id=int(row.id)
            )
            if (
                server_code not in member_codes
                and server_code not in platform_default_codes
            ):
                return DesiredStateMutation(self._as_item(row), False, old)
            created = default_exclusions.exclude_mcp(
                session, bot_id=bot_id, owner_id=owner_id,
                set_id=int(row.id), server_code=server_code,
            )
            # An active ordinary Set can still supply the MCP after Default
            # exclusion. Bot overrides are independent of either supply source.
            active_ordinary_claim = any(
                old.set_active[set_id]
                and any(member[0] == server_code for member in members)
                for set_id, members in old.mcp_memberships.items()
            )
            removed_installation = 0
            if not active_ordinary_claim:
                removed_installation = mcp_installations.uninstall(
                    session, bot_id=bot_id, owner_id=owner_id,
                    env=get_current_env(), server_codes={server_code},
                )
            if not created and removed_installation == 0:
                return DesiredStateMutation(self._as_item(row), False, old)
            session.flush()
            return DesiredStateMutation(
                self._as_item(row), True, old,
                mcp_codes=frozenset({server_code}),
            )

    def unexclude_default_mcp(
        self, *, bot_id: str, owner_id: str, set_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        with self._skill_mutation_session() as session:
            excluded_default_ids = default_exclusions.lock_mcp_exclusions(
                session, bot_id=bot_id, owner_id=owner_id,
                server_code=server_code,
            )
            row = self._default_set(
                session, bot_id=bot_id, owner_id=owner_id, set_id=set_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            member_codes = set_member_mcp_codes(
                self._scope, session, skill_set_id=int(row.id)
            )
            restores_supply = server_code in member_codes | platform_default_codes
            if int(row.id) in excluded_default_ids and restores_supply:
                context_sets = self._bot_sets(
                        session, bot_id=bot_id, owner_id=owner_id,
                        engine_type=engine_type, default_engine_types=default_engine_types,
                    )
                active_set_claim = self._has_active_mcp_set_claim(
                    session,
                    bot_sets=context_sets,
                    membership_set_ids=self._mcp_referencing_set_ids(
                        session, server_code=server_code
                    ),
                    server_code=server_code, bot_id=bot_id, owner_id=owner_id,
                )
                require_can_join_set(
                    is_directly_active=(
                        server_code in old.mcp_installations and not active_set_claim
                    ),
                    is_in_another_set=any(
                        member[0] == server_code
                        for members in old.mcp_memberships.values()
                        for member in members
                    ),
                    conflict_context=SkillSetConflictContext(
                        bot_id, "mcp", server_code, server_code, server_code,
                        tuple(ConflictingSkillSet(int(item.id), item.name) for item in context_sets
                              if any(member[0] == server_code for member in old.mcp_memberships.get(int(item.id), ()))),
                    ),
                )
            removed = default_exclusions.unexclude_mcp(
                session, bot_id=bot_id, owner_id=owner_id,
                set_id=int(row.id), server_code=server_code,
            )
            if not removed:
                return DesiredStateMutation(self._as_item(row), False, old)
            if server_code in member_codes:
                mcp_installations.install(
                    session, bot_id=bot_id, owner_id=owner_id,
                    env=get_current_env(), server_code=server_code,
                )
            session.flush()
            return DesiredStateMutation(
                self._as_item(row), True, old,
                mcp_codes=frozenset({server_code}) if restores_supply else frozenset(),
            )

    def excluded_default_mcp_codes(
        self, *, bot_id: str, owner_id: str, set_id: str
    ) -> set[str]:
        """The owner's MCP exclusions from one Default Set."""
        with self._db.orm_session() as session:
            return excluded_mcp_codes(
                session, bot_id=bot_id, owner_id=owner_id, set_id=int(set_id)
            )

    def install_mcp(
        self, *, bot_id: str, owner_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        with self._skill_mutation_session() as session:
            require_direct_mcp_control_allowed(
                server_code=server_code,
                platform_default_codes=self._effective_direct_policy(
                    session, bot_id=bot_id, owner_id=owner_id, server_code=server_code,
                    platform_default_codes=platform_default_codes, engine_type=engine_type,
                    default_engine_types=default_engine_types,
                ),
            )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            self._require_not_set_managed(
                session,
                member=server_code,
                set_ids=self._mcp_referencing_set_ids(
                    session, server_code=server_code
                ),
                bot_id=bot_id,
                owner_id=owner_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            if server_code in old.mcp_installations:
                return DesiredStateMutation({}, False, old)
            mcp_installations.install(
                session, bot_id=bot_id, owner_id=owner_id,
                env=get_current_env(), server_code=server_code,
            )
            session.flush()
            return DesiredStateMutation(
                {}, True, old, mcp_codes=frozenset({server_code})
            )

    def set_mcp_override(
        self,
        *,
        bot_id: str,
        owner_id: str,
        server_code: str,
        config: dict | None,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """Atomically install one direct MCP and replace its Bot override."""
        with self._skill_mutation_session() as session:
            manifest_direct = self._manifest_direct_mcp_in_session(
                session,
                bot_id=bot_id,
                owner_id=owner_id,
                server_code=server_code,
                platform_default_codes=platform_default_codes,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            if not manifest_direct:
                require_direct_mcp_control_allowed(
                    server_code=server_code,
                    platform_default_codes=self._effective_direct_policy(
                        session, bot_id=bot_id, owner_id=owner_id, server_code=server_code,
                        platform_default_codes=platform_default_codes, engine_type=engine_type,
                        default_engine_types=default_engine_types,
                    ),
                )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            if not manifest_direct:
                self._require_not_set_managed(
                    session,
                    member=server_code,
                    set_ids=self._mcp_referencing_set_ids(
                        session, server_code=server_code
                    ),
                    bot_id=bot_id,
                    owner_id=owner_id,
                    engine_type=engine_type,
                    default_engine_types=default_engine_types,
                )
            installed = mcp_installations.install(
                session,
                bot_id=bot_id,
                owner_id=owner_id,
                env=get_current_env(),
                server_code=server_code,
            )
            override_changed = bot_mcp_configs.replace(
                session,
                bot_id=bot_id,
                owner_id=owner_id,
                env=get_current_env(),
                server_code=server_code,
                config=config,
            )
            session.flush()
            return DesiredStateMutation(
                {},
                installed or override_changed,
                old,
                mcp_codes=frozenset({server_code}) if installed else frozenset(),
                updated_mcp_codes=(
                    frozenset({server_code})
                    if override_changed and not installed
                    else frozenset()
                ),
            )

    def get_mcp_overrides(self, *, bot_id: str, owner_id: str) -> dict[str, dict]:
        with self._db.orm_session() as session:
            return bot_mcp_configs.get_all(
                session, bot_id=bot_id, owner_id=owner_id, env=get_current_env()
            )

    def uninstall_mcp(
        self, *, bot_id: str, owner_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        with self._skill_mutation_session() as session:
            manifest_direct = self._manifest_direct_mcp_in_session(
                session,
                bot_id=bot_id,
                owner_id=owner_id,
                server_code=server_code,
                platform_default_codes=platform_default_codes,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            if not manifest_direct:
                require_direct_mcp_control_allowed(
                    server_code=server_code,
                    platform_default_codes=self._effective_direct_policy(
                        session, bot_id=bot_id, owner_id=owner_id, server_code=server_code,
                        platform_default_codes=platform_default_codes, engine_type=engine_type,
                        default_engine_types=default_engine_types,
                    ),
                )
            old = self._snapshot(session, bot_id, owner_id, engine_type=engine_type)
            if not manifest_direct:
                self._require_not_set_managed(
                    session,
                    member=server_code,
                    set_ids=self._mcp_referencing_set_ids(
                        session, server_code=server_code
                    ),
                    bot_id=bot_id,
                    owner_id=owner_id,
                    engine_type=engine_type,
                    default_engine_types=default_engine_types,
                )
            changed = mcp_installations.uninstall(
                session, bot_id=bot_id, owner_id=owner_id,
                env=get_current_env(), server_codes={server_code},
            ) > 0
            override_removed = (
                bot_mcp_configs.delete(
                    session, bot_id=bot_id, owner_id=owner_id,
                    env=get_current_env(),
                    server_codes={server_code},
                )
                > 0
            )
            session.flush()
            return DesiredStateMutation(
                {},
                changed or override_removed,
                old,
                mcp_codes=frozenset({server_code}) if changed else frozenset(),
                updated_mcp_codes=(
                    frozenset({server_code}) if override_removed else frozenset()
                ),
            )

    def list_installed_mcps(self, *, bot_id: str, owner_id: str, engine_type: str | None = None) -> set[str]:
        with self._db.orm_session() as session:
            return self._mcp_installations(session, bot_id, owner_id)


    def _effective_direct_policy(
        self,
        session,
        *,
        bot_id,
        owner_id,
        server_code,
        platform_default_codes,
        engine_type,
        default_engine_types,
    ):
        excluded_ids = default_exclusions.lock_mcp_exclusions(
            session, bot_id=bot_id, owner_id=owner_id, server_code=server_code
        )
        applicable = {
            int(row.id)
            for row in self._bot_sets(
                session,
                bot_id=bot_id,
                owner_id=owner_id,
                engine_type=engine_type,
                default_engine_types=default_engine_types,
            )
            if row.is_default
        }
        return (
            platform_default_codes - {server_code}
            if applicable and applicable <= excluded_ids
            else platform_default_codes
        )
