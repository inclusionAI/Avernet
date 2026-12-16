"""Distributed hand-off collaboration-mode domain object."""

from dataclasses import dataclass
from typing import ClassVar

from .base import StandardCollabMode


@dataclass(frozen=True)
class CollabModeHandOff(StandardCollabMode):
    name: ClassVar[str] = "CollabModeHandOff"
    template_id: ClassVar[str] = "relay_distributed"
