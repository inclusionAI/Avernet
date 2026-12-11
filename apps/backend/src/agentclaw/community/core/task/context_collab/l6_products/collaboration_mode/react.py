"""Central React collaboration-mode domain object."""

from dataclasses import dataclass
from typing import ClassVar

from .base import StandardCollabMode


@dataclass(frozen=True)
class CollabModeReact(StandardCollabMode):
    name: ClassVar[str] = "CollabModeReact"
    template_id: ClassVar[str] = "relay_central"
