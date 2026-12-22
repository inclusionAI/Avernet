"""Shared traversal policy for legacy and OpenAPI workspace filename search."""
from __future__ import annotations

from agentclaw.community.core.workspace.protected_entries import PROTECTED_ROOT_DIRS


SEARCH_MAX_ENTRIES = 500
_SKILLS_LOCAL_RELPATH = "skills/skills-local"
_POOL_SKILLS_LOCAL_RELPATH = "skills-pool/skills-local"


def search_should_descend(path: str) -> bool:
    """Return whether recursive search may enter this relative directory."""
    segments = path.split("/")
    if any(segment.startswith(".") for segment in segments):
        return False
    if segments[0] not in PROTECTED_ROOT_DIRS:
        return True
    return any(
        path == local_path.split("/")[0]
        or path == local_path
        or path.startswith(local_path + "/")
        for local_path in (
            _SKILLS_LOCAL_RELPATH,
            _POOL_SKILLS_LOCAL_RELPATH,
        )
    )
