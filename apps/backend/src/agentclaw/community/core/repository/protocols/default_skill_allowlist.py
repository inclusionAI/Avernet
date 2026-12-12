"""Persistence seam for revision-checked Default Skill allowlist edits."""

from __future__ import annotations

from collections.abc import Callable

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agentclaw.community.core.repository.default_skill_allowlist_types import (
        AllowlistSkillInventory,
    )


class DefaultSkillAllowlistOpsRepositoryProtocol(Protocol):
    @abstractmethod
    def edit(
        self,
        *,
        env: str,
        tenant: str,
        skill_id: int,
        mutate: Callable[
            [str, bool, Callable[[bool], AllowlistSkillInventory | None]], str
        ],
    ) -> None:
        """Commit an edit under the config and Skill row locks."""
        ...
