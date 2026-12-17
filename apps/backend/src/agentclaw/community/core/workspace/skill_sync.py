"""Relative Skills paths shared by filesystem sandbox build plans."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SkillSyncPaths:
    """The two stores share a basename, but have different parent directories."""

    legacy_root: str = "workspace/skills"
    pool_root: str = "workspace/skills-pool"
    local_name: str = "skills-local"

    @property
    def runtime_excludes(self) -> tuple[str, ...]:
        # Snapshots must retain the Pool root and its local store, even if empty.
        return (
            f"{self.legacy_root}/skills-repo",
            f"{self.legacy_root}/.skills-repo*",
            f"{self.legacy_root}/.{self.local_name}.pool-*",
            *(f"{self.pool_root}/{name}" for name in (
                "skills-repo", ".skills-repo*", "skill-center", ".skill-center*",
                ".pool-ready", ".pool-active",
                ".pool-active.tmp-*",
                ".migration-quarantine", ".cutover-baseline-*", ".post-sync-*",
            )),
        )

    def transfer_excludes(self, defaults: list[str]) -> list[str]:
        return list(dict.fromkeys((*defaults, *self.runtime_excludes)))


FILESYSTEM_SKILL_SYNC = SkillSyncPaths()
