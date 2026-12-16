"""Open-discussion collaboration-mode domain object."""

from dataclasses import dataclass
from typing import ClassVar

from .base import StandardCollabMode


@dataclass(frozen=True)
class CollabModeOpen(StandardCollabMode):
    name: ClassVar[str] = "CollabModeOpen"
    template_id: ClassVar[str] = "open_discuss"
