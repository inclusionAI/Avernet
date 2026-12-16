"""Persistence contract for canonical Bot-scoped SkillSet mutations."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Callable, ContextManager, Mapping, Protocol

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agentclaw.community.core.skill_center.default_skill_allowlist import DefaultSkillEligibility
    from agentclaw.community.core.skill_center.skill_set_apply import (
        BotCapabilityScope, DefaultExclusionChange, ResolvedSkillSetWrite, SkillSetApplySnapshot,
    )
    from agentclaw.community.core.ports.mcp_config import McpConfigWriteIntent
    from agentclaw.community.core.skill_center.legacy_skill_set_compatibility import (
        LegacySkillSetScope,
    )
    from agentclaw.community.core.ports.activation_port import DirectSkillRemoval
    from agentclaw.community.core.repository.capability_desired_state_types import (
        InstallationFlushPlan,
        CapabilityDesiredState,
        CliSetScope,
        DesiredStateMutation,
    )


class CapabilityDesiredStateRepositoryProtocol(Protocol):
    """Tenant/env-scoped atomic SkillSet desired-state operations.

    Membership, activation, Default exclusion, Installation reconciliation and
    capability compensation preserve Bot MCP overrides. Explicit Direct MCP
    uninstall, configuration replacement and Bot deletion own their cleanup.
    """

    @abstractmethod
    def commit_capability_mutation(
        self, *, bot_id: str, entity_id: str,
        mutation: Callable[[], DesiredStateMutation],
        require_bot: bool,
        direct_clis: frozenset[str] | None = None,
    ) -> DesiredStateMutation:
        """Commit a capability command under the Bot mutation fence."""
        ...

    @abstractmethod
    def read_direct_skill_snapshot(self, *, scope: BotCapabilityScope) -> SkillSetApplySnapshot: ...

    @abstractmethod
    def read_apply_snapshot(
        self, *, scope: BotCapabilityScope, platform_default_codes: frozenset[str],
        include_skill_policy: bool = True,
    ) -> SkillSetApplySnapshot:
        """Read raw members, scoped exclusions and Installation without writes."""
        ...

    @abstractmethod
    def replace_apply_skill_sets(
        self,
        *,
        scope: BotCapabilityScope,
        sets: tuple[ResolvedSkillSetWrite, ...],
        remove_names: tuple[str, ...],
        default_change: DefaultExclusionChange,
        platform_default_codes: frozenset[str],
        mcp_catalog_entries: Mapping[str, Mapping[str, Any]],
        cli_signal: Callable[[Session], None] | None = None,
        cli_online: bool = True,
    ) -> DesiredStateMutation:
        """Commit planned named Sets, members, exclusions and Installation atomically."""
        ...

    @abstractmethod
    def skill_batch(self, *, bot_id: str, owner_id: str) -> ContextManager[None]:
        """Atomically commit a sequence of Skill membership mutations."""
        ...

    @abstractmethod
    def purge_bot_installations(
        self, *, bot_id: str, owner_id: str, env: str
    ) -> dict[str, int]:
        """Remove both Installation tables and Bot MCP overrides on Bot deletion."""
        ...

    @abstractmethod
    def list_sets(
        self,
        *,
        bot_id: str,
        owner_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        include_owned_defaults: bool = False,
    ) -> list[dict]:
        """Read platform Defaults and ordinary owned Sets without reconciliation.

        ``include_owned_defaults`` also includes Bot-owned legacy Defaults with
        reconciliation engine/env/tenant scope, regardless of active status.
        Platform Defaults retain ``default_engine_types`` precedence.
        """
        ...
    @abstractmethod
    def flush_installations(
        self,
        *,
        bot_id: str,
        owner_id: str,
        env: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        staff_id: str | None = None,
        eligibility: DefaultSkillEligibility | None = None,
    ) -> InstallationFlushPlan:
        """Atomically make Installation agree with SkillSet membership.

        ``default_engine_types`` scopes both halves: which platform Default the
        Bot inherits, and which Defaults are retired — the ones in this tuple
        that are not the inherited one. It is the same tuple the activation
        guards gate on, so the retirement can only reach Sets whose members
        those guards refuse direct control of.
        """
        ...
    @abstractmethod
    def sync_default_installations(
        self,
        *,
        bot_id: str,
        owner_id: str,
        env: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        staff_id: str | None = None,
        eligibility: DefaultSkillEligibility | None = None,
    ) -> InstallationFlushPlan:
        """Materialize only the applicable Default Set and its exclusions.

        This is the post-backfill reader migration path.  It intentionally
        does not repair ordinary SkillSet history or infer provenance for a
        removed Default membership.
        """
        ...
    @abstractmethod
    def initialize_installations(
        self,
        *,
        bot_id: str,
        owner_id: str,
        env: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        staff_id: str | None = None,
    ) -> InstallationFlushPlan:
        """Insert missing active Set facts without deleting existing rows."""
        ...
    @abstractmethod
    def list_member_skill_ids(
        self,
        *,
        bot_id: str,
        owner_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        staff_id: str | None = None,
    ) -> frozenset[int]:
        """Read the Bot's Set reachability without materializing Installation."""
        ...
    @abstractmethod
    def resolve_legacy_set_scope(
        self, *, set_id: str
    ) -> LegacySkillSetScope | None:
        """Resolve an ordinary Set address; return ``None`` for System Default."""
        ...
    @abstractmethod
    def create_set(
        self,
        *,
        bot_id: str,
        owner_id: str,
        name: str,
        description: str | None,
        engine_type: str | None = None,
    ) -> dict: ...
    @abstractmethod
    def get_set(
        self, *, bot_id: str, owner_id: str, set_id: str, engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> dict: ...
    @abstractmethod
    def update_set(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        name: str | None,
        description: str | None,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> dict: ...

    @abstractmethod
    def list_set_clis(self, *, scope: CliSetScope, set_id: str, default_items: dict[str, dict]) -> list[dict]: ...

    @abstractmethod
    def list_managed_cli_codes(self, *, scope: CliSetScope, bot_pk: int) -> set[str]: ...

    @abstractmethod
    def excluded_default_cli_codes(self, *, scope: CliSetScope, set_id: int | None = None) -> set[str]: ...

    @abstractmethod
    def mutate_set_cli(
        self, *, scope: CliSetScope, set_id: str, cli_code: str, present: bool,
        user_id: str, metadata: dict, cli_signal: Callable[[Session], None] | None = None,
    ) -> DesiredStateMutation: ...

    @abstractmethod
    def mutate_direct_cli(
        self, *, bot: dict, cli_code: str, installed: bool, actor_id: str, lock_epoch: int | None,
        runtime_installed: bool, cli_signal: Callable[[Session], None],
    ) -> str: ...

    @abstractmethod
    def delete_set(
        self, *, bot_id: str, owner_id: str, set_id: str, engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None, cli_online: bool = True,
    ) -> None: ...
    @abstractmethod
    def list_skills(
        self, *, bot_id: str, owner_id: str, set_id: str, engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> list[dict]: ...
    @abstractmethod
    def list_mcps(
        self, *, bot_id: str, owner_id: str, set_id: str, engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> list[dict]: ...
    @abstractmethod
    def resolve_legacy_skill_id(self, *, bot_id: str, identifier: str) -> str: ...
    @abstractmethod
    def add_skill(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def remove_skill(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def add_mcp(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        server_code: str,
        platform_default_codes: frozenset[str],
        name: str,
        description: str | None,
        icon: str | None,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """Add an ordinary member; reject caller-resolved platform defaults.

        Policy codes include excluded defaults. Resolve with the target Bot's
        engine/template/ext-info before entering this UoW; lookup errors must
        propagate rather than being replaced with an empty set.
        """
        ...
    @abstractmethod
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
        """Install one direct MCP and replace its Bot override atomically."""
        ...

    @abstractmethod
    def get_mcp_overrides(self, *, bot_id: str, owner_id: str) -> dict[str, dict]:
        """Return the Bot's explicit overrides keyed by server code."""
        ...

    @abstractmethod
    def remove_mcp(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        server_code: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def exclude_default_skill(
        self, *, bot_id: str, owner_id: str, set_id: str, skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """Default-Set per-Bot opt-out (spec E.11): exclusion row +
        Installation delta in one transaction; ``changed=False`` when the
        member is already excluded."""
        ...
    @abstractmethod
    def unexclude_default_skill(
        self, *, bot_id: str, owner_id: str, set_id: str, skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def exclude_default_mcp(
        self, *, bot_id: str, owner_id: str, set_id: str, server_code: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        platform_default_codes: frozenset[str] = frozenset(),
    ) -> DesiredStateMutation:
        """``platform_default_codes`` is the caller-resolved engine/template
        default policy — the unmaterialized half of Default-Set MCP
        membership. A code in neither it nor the association rows is refused
        as ``changed=False`` without writing an exclusion row."""
        ...
    @abstractmethod
    def unexclude_default_mcp(
        self, *, bot_id: str, owner_id: str, set_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """Restore actual row/policy supply only after the ownership guard.

        The caller supplies the current engine/template policy so a policy
        restore is distinguishable from clearing a stale exclusion.
        """
        ...
    @abstractmethod
    def excluded_default_skill_ids(
        self, *, bot_id: str, owner_id: str, set_id: str
    ) -> set[int]: ...
    @abstractmethod
    def excluded_default_mcp_codes(
        self, *, bot_id: str, owner_id: str, set_id: str
    ) -> set[str]: ...
    @abstractmethod
    def set_supplied_capabilities(
        self, *, bot_id: str, owner_id: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The skill runtime names and MCP codes the bot's Sets supply (an apply's conflicts)."""
        ...
    @abstractmethod
    def claim_apply_skill(
        self, *, bot_id: str, owner_id: str, skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """An apply's Direct Skill claim; refuses a runtime name a Set supplies."""
        ...
    @abstractmethod
    def remove_apply_skills_batch(
        self, *, bot_id: str, owner_id: str, skills: dict[int, str],
        engine_type: str | None, default_engine_types: tuple[str, ...],
    ) -> dict[int, DirectSkillRemoval]: ...

    @abstractmethod
    def remove_apply_skill(
        self, *, bot_id: str, owner_id: str, skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """An apply's removal of one Direct Skill; refuses one a Set supplies."""
        ...
    @abstractmethod
    def claim_apply_mcp(
        self, *, bot_id: str, owner_id: str, server_code: str,
        config: McpConfigWriteIntent[dict[str, Any]], platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """A Direct MCP claim plus atomic configuration action; refuses current Set supply.

        PRESERVE performs no configuration write; None clears; a mapping
        replaces the complete Bot override. Supply is rechecked under lock.
        """
        ...
    @abstractmethod
    def manifest_direct_mcp_exists(
        self, *, bot_id: str, owner_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> bool:
        """Whether a legacy Manifest claim (Default exclusion plus Installation) holds this MCP server Direct;
        the ordinary MCP commands let a user manage such a server."""
        ...
    @abstractmethod
    def remove_apply_mcp(
        self, *, bot_id: str, owner_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """An apply's removal of one Direct MCP server; refuses one a Set supplies."""
        ...
    @abstractmethod
    def install_skill(
        self, *, bot_id: str, owner_id: str, skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """Write the direct Installation fact for one Skill.

        R1 is decided under the transaction: a Skill held by any Bot ordinary
        Set or unexcluded applicable Default refuses direct
        control with ``RESOURCE_MANAGED_BY_SKILL_SET``.
        """
        ...
    @abstractmethod
    def uninstall_skill(
        self, *, bot_id: str, owner_id: str, skill_id: str,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def install_mcp(
        self, *, bot_id: str, owner_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation:
        """The MCP twin of :meth:`install_skill`, plus platform-policy ownership.

        ``platform_default_codes`` is resolved strictly from the Bot's
        engine/template context. A matching unexcluded code refuses Direct control; actual scoped
        exclusions release Default ownership inside this transaction.
        """
        ...
    @abstractmethod
    def uninstall_mcp(
        self, *, bot_id: str, owner_id: str, server_code: str,
        platform_default_codes: frozenset[str],
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def list_installed_mcps(
        self, *, bot_id: str, owner_id: str, engine_type: str | None = None
    ) -> set[str]: ...
    @abstractmethod
    def set_skill_set_active(
        self,
        *,
        bot_id: str,
        owner_id: str,
        set_id: str,
        active: bool,
        engine_type: str | None = None,
        default_engine_types: tuple[str, ...] | None = None,
        cli_signal: Callable[[Session], None] | None = None,
        cli_online: bool = True,
    ) -> DesiredStateMutation: ...
    @abstractmethod
    def snapshot_desired_state(
        self, *, bot_id: str, owner_id: str, engine_type: str | None = None
    ) -> CapabilityDesiredState: ...
    @abstractmethod
    def restore_desired_state(
        self,
        *,
        bot_id: str,
        owner_id: str,
        state: CapabilityDesiredState,
        engine_type: str | None = None,
    ) -> None:
        """Restore capability facts without deleting or rolling back Bot overrides."""
        ...
