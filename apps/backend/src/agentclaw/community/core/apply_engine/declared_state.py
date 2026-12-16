"""Producer-owned declaration reads and typed artifact-file participation.

Provision reads category participation through the producer; the closing apply
uses its compiled DesiredState, so delivery never interprets document grammar.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.apply_engine.desired_state import DesiredState


@runtime_checkable
class DeclaredStateSource(Protocol):
    """The declared state of a bot, or ``None`` when the platform holds none for it."""

    @abstractmethod
    def get(self, *, entity_id: str, bot_id: str) -> object | None: ...

    @abstractmethod
    def declared_categories(self, *, entity_id: str, bot_id: str) -> frozenset[str]:
        """Artifact file categories declared, including explicit empty targets."""
        ...


__all__ = ["DeclaredStateSource", "artifact_categories_for"]


def artifact_categories_for(state: DesiredState) -> frozenset[str]:
    """Translate typed file participation to the artifact vocabulary."""
    categories = set()
    if state.identity is not None:
        categories.add("identity_files")
    if state.resources is not None:
        categories.add("resources")
    if state.capabilities is not None:
        target = state.capabilities.entries[0]
        if target.skills is not None or target.skill_sets is not None:
            categories.add("skills")
    return frozenset(categories)
