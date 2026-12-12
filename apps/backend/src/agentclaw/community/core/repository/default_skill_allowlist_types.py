"""Inventory facts for Default Skill allowlist writes."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AllowlistSkillInventory:
    name: str
    git_path: str
    has_published_version: bool
    unknown_installations: int
    default_owners: tuple[str | None, ...]
