"""Build logical mapping intent and validate Engine resolution evidence."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

from agentclaw.community.kernel.skill_mapping_identity import mapping_source, source_tail
from agentclaw.community.core.skills_pool.models import (
    PoolSkillMapping,
    RegisteredSkillAsset,
)

MAPPING_CONTRACT_V2 = "skills-pool-mapping-v2"
MAPPING_CONTRACT_V3 = "skills-pool-mapping-v3"


class RuntimeMappingNameConflictError(ValueError):
    """Different selected assets claim one canonical runtime entry name."""


def mapping_contract_for(
    mappings: list[PoolSkillMapping],
    supported_versions: object,
) -> str:
    """Select the newest contract required by a complete mapping snapshot."""

    if not any(mapping.corpus == "center" for mapping in mappings):
        return MAPPING_CONTRACT_V2
    if not isinstance(supported_versions, list) or MAPPING_CONTRACT_V3 not in supported_versions:
        raise ValueError("runtime does not explicitly support mapping v3")
    return MAPPING_CONTRACT_V3


def local_skill_name(asset: RegisteredSkillAsset) -> str:
    if not asset.git_path.startswith("local://"):
        raise ValueError(f"skill {asset.skill_id} is not local")
    return source_tail(asset.git_path, "local://").name


def build_logical_skill_mappings(
    assets: list[RegisteredSkillAsset],
) -> list[PoolSkillMapping]:
    mappings: list[PoolSkillMapping] = []
    targets: dict[str, str] = {}
    for asset in assets:
        corpus, relative, identity = mapping_source(
            asset.git_path, asset.skill_uuid, asset.sc_version_number
        )
        # ac_skill.name is the runtime target; the locator identifies its source.
        link_name = asset.name
        if targets.get(link_name) == identity:
            continue
        if link_name in targets:
            raise RuntimeMappingNameConflictError(
                f"duplicate managed target: {link_name}"
            )
        targets[link_name] = identity
        mappings.append(
            PoolSkillMapping(
                corpus=corpus,
                relative_path=None if relative is None else relative.as_posix(),
                link_name=link_name,
                skill_uuid=asset.skill_uuid if corpus == "center" else None,
                sc_version_number=(asset.sc_version_number if corpus == "center" else None),
            )
        )
    return mappings


def build_retirement_skill_mappings(
    assets: Sequence[RegisteredSkillAsset],
) -> list[PoolSkillMapping]:
    """Build per-asset mapping candidates without rejecting duplicate link names.

    Used as retirement candidates when a pre-mutation snapshot has conflicting
    active assets targeting one runtime entry name. Every asset must still have
    a valid source locator so callers fail closed rather than silently dropping
    potential retirements.
    """
    mappings: list[PoolSkillMapping] = []
    seen: set[PoolSkillMapping] = set()
    for asset in assets:
        corpus, relative, _identity = mapping_source(
            asset.git_path, asset.skill_uuid, asset.sc_version_number
        )
        mapping = PoolSkillMapping(
            corpus=corpus,
            relative_path=None if relative is None else relative.as_posix(),
            link_name=asset.name,
            skill_uuid=asset.skill_uuid if corpus == "center" else None,
            sc_version_number=(asset.sc_version_number if corpus == "center" else None),
        )
        if mapping in seen:
            continue
        seen.add(mapping)
        mappings.append(mapping)
    return mappings


def retired_logical_skill_mappings(
    previous: list[PoolSkillMapping],
    current: list[PoolSkillMapping],
) -> list[PoolSkillMapping]:
    """Return exact previous identities no longer selected by product state."""

    current_by_target = {mapping.link_name: mapping for mapping in current}
    return [
        mapping
        for mapping in previous
        if current_by_target.get(mapping.link_name) != mapping
    ]


def retirement_request(
    candidates: Sequence[PoolSkillMapping],
    current: Sequence[PoolSkillMapping],
) -> list[PoolSkillMapping]:
    """Select one historical identity per unclaimed target for the Runtime contract."""
    supplied = {mapping.link_name for mapping in current}
    selected: dict[str, PoolSkillMapping] = {}
    for mapping in candidates:
        if mapping.link_name not in supplied:
            selected.setdefault(mapping.link_name, mapping)
    return list(selected.values())


def merge_retired_logical_skill_mappings(
    *groups: list[PoolSkillMapping],
    current: list[PoolSkillMapping],
) -> list[PoolSkillMapping]:
    """Keep durable retirements unless the exact identity became active again."""

    active = set(current)
    merged: list[PoolSkillMapping] = []
    seen: set[PoolSkillMapping] = set()
    for group in groups:
        for mapping in group:
            if mapping in active or mapping in seen:
                continue
            seen.add(mapping)
            merged.append(mapping)
    return merged


def logical_skill_mappings_from_evidence(
    evidence: dict[str, object] | None,
) -> list[PoolSkillMapping]:
    """Parse durable retirement candidates without trusting stored JSON."""

    if not isinstance(evidence, dict) or "retired_mappings" not in evidence:
        return []
    raw_mappings = evidence["retired_mappings"]
    if not isinstance(raw_mappings, list):
        raise ValueError("invalid retired mapping evidence")
    parsed: list[PoolSkillMapping] = []
    targets: dict[str, PoolSkillMapping] = {}
    for raw in raw_mappings:
        if not isinstance(raw, dict):
            raise ValueError("invalid retired mapping evidence")
        corpus = raw.get("corpus")
        relative_path = raw.get("relative_path")
        link_name = raw.get("link_name")
        if corpus == "center":
            if set(raw) != {
                "corpus",
                "skill_uuid",
                "sc_version_number",
                "link_name",
            }:
                raise ValueError("invalid retired mapping evidence")
            skill_uuid = raw.get("skill_uuid")
            sc_version_number = raw.get("sc_version_number")
            if not all(
                isinstance(value, str) and value
                for value in (skill_uuid, sc_version_number, link_name)
            ):
                raise ValueError("invalid retired mapping evidence")
            mapping = PoolSkillMapping(
                corpus="center",
                relative_path=None,
                link_name=link_name,
                skill_uuid=skill_uuid,
                sc_version_number=sc_version_number,
            )
            if link_name in targets and targets[link_name] != mapping:
                raise ValueError("ambiguous retired mapping evidence")
            targets[link_name] = mapping
            if mapping not in parsed:
                parsed.append(mapping)
            continue
        if set(raw) != {"corpus", "relative_path", "link_name"}:
            raise ValueError("invalid retired mapping evidence")
        if (
            corpus not in {"local", "repo"}
            or not isinstance(relative_path, str)
            or not isinstance(link_name, str)
        ):
            raise ValueError("invalid retired mapping evidence")
        path = PurePosixPath(relative_path)
        if (
            not relative_path
            or relative_path.strip() != relative_path
            or path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != relative_path
            or not link_name
            or link_name.strip() != link_name
            or "/" in link_name
            or "\\" in link_name
            or link_name in {".", ".."}
        ):
            raise ValueError("invalid retired mapping evidence")
        mapping = PoolSkillMapping(
            corpus=corpus,
            relative_path=relative_path,
            link_name=link_name,
        )
        if link_name in targets and targets[link_name] != mapping:
            raise ValueError("ambiguous retired mapping evidence")
        targets[link_name] = mapping
        if mapping not in parsed:
            parsed.append(mapping)
    return parsed


def local_locators_from_evidence(
    assets: list[RegisteredSkillAsset],
    names: list[str],
    evidence: dict[str, object] | None,
) -> dict[int, str]:
    # ``local_locators`` carries no information when this Bot has no Local
    # Skills.  Older runtime mapping consumers omit that empty field, so retain
    # compatibility with their valid zero-Local-Skill response shape.  An
    # explicit null or a malformed value remains invalid evidence.
    if (
        not assets
        and not names
        and isinstance(evidence, dict)
        and "local_locators" not in evidence
    ):
        return {}
    raw_locators = (
        evidence.get("local_locators") if isinstance(evidence, dict) else None
    )
    if not isinstance(raw_locators, dict) or set(raw_locators) != set(names):
        raise ValueError(
            "Engine locator evidence does not match registered local Skills"
        )
    locators: dict[int, str] = {}
    for asset, name in zip(assets, names, strict=True):
        locator = raw_locators.get(name)
        if not isinstance(locator, str) or not locator.startswith("local:///"):
            raise ValueError(f"Engine returned an invalid local locator for {name}")
        path = PurePosixPath(locator[len("local://") :])
        if (
            not path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != locator[len("local://") :]
        ):
            raise ValueError(f"Engine returned an invalid local locator for {name}")
        locators[asset.skill_id] = locator
    return locators


__all__ = [
    "build_logical_skill_mappings",
    "build_retirement_skill_mappings",
    "logical_skill_mappings_from_evidence",
    "local_locators_from_evidence",
    "local_skill_name",
    "mapping_contract_for",
    "merge_retired_logical_skill_mappings",
    "retired_logical_skill_mappings",
    "retirement_request",
    "RuntimeMappingNameConflictError",
]
