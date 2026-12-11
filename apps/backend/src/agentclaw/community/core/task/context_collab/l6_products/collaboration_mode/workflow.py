"""Workflow collaboration-mode domain object."""

from dataclasses import dataclass
from typing import ClassVar

from .base import StandardCollabMode


@dataclass(frozen=True)
class CollabModeWorkflow(StandardCollabMode):
    name: ClassVar[str] = "CollabModeWorkflow"
    template_id: ClassVar[str] = "workflow"
