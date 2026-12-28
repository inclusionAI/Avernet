"""Resolve typed, transport-independent Skill and Skill/MCP projections.

The resolver is deliberately a pure domain service.  Its only input is the
already-authorized desired state: active Installation assets, active normal
SkillSet members, System Defaults, and the MCP/CLI facts those inputs select.
It neither reads legacy Default exclusions nor treats a runtime result as
desired state. ``resolve_skills`` returns the complete Skill half;
``resolve`` returns the complete Skill/MCP/CLI snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass

from agentclaw.community.core.skills_pool.mapping_intent import (
    RuntimeMappingNameConflictError,
    build_logical_skill_mappings,
    build_retirement_skill_mappings,
)
from agentclaw.community.core.skill_center.mcp_dependency_scope import (
    mcp_dependency_codes,
)
from agentclaw.community.core.skills_pool.models import (
    PoolSkillMapping,
    RegisteredSkillAsset,
)


class RuntimeNameConflictError(ValueError):
    """Two distinct desired assets resolve to one runtime name."""

    def __init__(
        self,
        *args: object,
        retirement_candidates: tuple[PoolSkillMapping, ...] | None = None,
    ) -> None:
        super().__init__(*args)
        self.retirement_candidates = retirement_candidates


@dataclass(frozen=True, slots=True)
class RuntimeDesiredState:
    """The complete, canonical input to one runtime reconciliation."""

    skills: tuple[RegisteredSkillAsset, ...]
    installed_mcp_server_codes: frozenset[str] = frozenset()
    system_default_mcp_server_codes: frozenset[str] = frozenset()
    system_default_cli_commands: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RuntimeSkillProjection:
    """Engine-neutral Skill snapshot used by a Skill-only projection."""

    skill_mappings: tuple[PoolSkillMapping, ...]
    skill_assets: tuple[RegisteredSkillAsset, ...]


@dataclass(frozen=True, slots=True)
class RuntimeProjection(RuntimeSkillProjection):
    """Engine-neutral full snapshot; adapters must apply it as a whole."""

    mcp_server_codes: tuple[str, ...]
    cli_commands: tuple[str, ...]


class RuntimeNamePolicy:
    """The sole policy for logical runtime names.

    ``ac_skill.name`` is the authority.  Locators are content addresses and
    must never influence the visible/runtime entry name.
    """

    @staticmethod
    def name_for(asset: RegisteredSkillAsset) -> str:
        name = asset.name
        if not isinstance(name, str) or not name or name.strip() != name:
            raise ValueError("invalid ac_skill.name for runtime projection")
        if "/" in name or "\\" in name or name in {".", ".."}:
            raise ValueError("unsafe ac_skill.name for runtime projection")
        return name


def resolve_effective_mcp_server_codes(
    state: RuntimeDesiredState,
) -> tuple[str, ...]:
    """Resolve every MCP supply selected by one desired-state snapshot.

    Explicit MCP Installation, system defaults, and dependencies declared by
    installed Skills are distinct facts. They meet only in this derived
    Effective projection; dependency supply is never materialized as an
    explicit MCP Installation row.
    """
    mcp_codes = set(state.installed_mcp_server_codes)
    mcp_codes.update(state.system_default_mcp_server_codes)
    for asset in state.skills:
        try:
            mcp_codes.update(mcp_dependency_codes(asset.mcp_dependencies))
        except ValueError as exc:
            raise ValueError(
                "invalid Skill MCP dependency in runtime projection"
            ) from exc
    if any(not isinstance(code, str) or not code for code in mcp_codes):
        raise ValueError("invalid MCP server code in runtime projection")
    return tuple(sorted(mcp_codes))


class RuntimeProjectionResolver:
    """Build the deduplicated Local/Repo/Center/MCP/CLI snapshot."""

    def resolve_skills(
        self, skills: tuple[RegisteredSkillAsset, ...]
    ) -> RuntimeSkillProjection:
        """Build the complete Skill half without inventing Non-Skill state."""
        # Validate all names before mapping so unsupported/ambiguous desired
        # state cannot be partially delivered by an Engine Adapter.
        assets = tuple(skills)
        for asset in assets:
            RuntimeNamePolicy.name_for(asset)
            if not asset.git_path.startswith(("local://", "git://", "center://")):
                raise ValueError("unsupported skill source in runtime projection")
        try:
            mappings = build_logical_skill_mappings(list(assets))
        except RuntimeMappingNameConflictError as exc:
            try:
                candidates: tuple[PoolSkillMapping, ...] | None = tuple(
                    build_retirement_skill_mappings(assets)
                )
            except ValueError:
                candidates = None
            raise RuntimeNameConflictError(
                str(exc),
                retirement_candidates=candidates,
            ) from exc
        return RuntimeSkillProjection(
            skill_mappings=tuple(mappings),
            skill_assets=assets,
        )

    def resolve(
        self,
        state: RuntimeDesiredState,
        *,
        resolve_skill_mappings: bool = True,
    ) -> RuntimeProjection:
        if resolve_skill_mappings:
            skills = self.resolve_skills(state.skills)
            skill_mappings = skills.skill_mappings
            skill_assets = skills.skill_assets
        else:
            skill_mappings = ()
            skill_assets = tuple(state.skills)
        return RuntimeProjection(
            skill_mappings=skill_mappings,
            skill_assets=skill_assets,
            mcp_server_codes=resolve_effective_mcp_server_codes(state),
            cli_commands=tuple(dict.fromkeys(state.system_default_cli_commands)),
        )


__all__ = [
    "RuntimeDesiredState",
    "RuntimeNameConflictError",
    "RuntimeNamePolicy",
    "RuntimeProjection",
    "RuntimeProjectionResolver",
    "RuntimeSkillProjection",
    "resolve_effective_mcp_server_codes",
]
