"""Operator commands for the Default Skill allowlist."""

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


class DefaultSkillAllowlistOpsError(ValueError):
    def __init__(self, code: str, *, affected_bots: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.affected_bots = affected_bots


@dataclass(frozen=True, slots=True)
class AllowlistEdit:
    operation: Literal["put", "patch", "delete"]
    skill_id: int
    expected_revision: int
    staff_ids: tuple[str, ...] = ()
    remove_staff_ids: tuple[str, ...] = ()
    force_existing_default: bool = False


@runtime_checkable
class DefaultSkillAllowlistOpsProtocol(Protocol):
    def list_rules(self) -> dict: ...

    def edit(self, command: AllowlistEdit, *, actor_id: str) -> dict: ...
