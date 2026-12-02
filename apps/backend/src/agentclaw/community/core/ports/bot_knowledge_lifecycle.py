"""Immutable facts for deferred Bot knowledge authorization, not runtime policy."""

from dataclasses import asdict, dataclass
from enum import StrEnum

TASK_TYPE = "bot_knowledge_lifecycle"
SCHEMA_VERSION = 1


def _identity(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ValueError("invalid lifecycle identity")
    return value  # Opaque identifiers are never stripped, folded or rewritten.


def _positive(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("invalid lifecycle integer")
    return value


@dataclass(frozen=True)
class BotKnowledgeSubject:
    bot_id: str
    owner_id: str
    entity_id: str
    space_id: int | None  # Legacy NULL is a real fact, not a synthetic Space.

    @classmethod
    def from_payload(cls, raw: object) -> "BotKnowledgeSubject":
        if not isinstance(raw, dict) or set(raw) != {
            "bot_id",
            "owner_id",
            "entity_id",
            "space_id",
        }:
            raise ValueError("invalid lifecycle subject")
        space_id = raw["space_id"]
        return cls(
            _identity(raw["bot_id"]),
            _identity(raw["owner_id"]),
            _identity(raw["entity_id"]),
            None if space_id is None else _positive(space_id),
        )


class BotKnowledgeChangeKind(StrEnum):
    ENTER = "enter"
    EXIT = "exit"
    MOVE = "move"
    OWNER_HANDOFF = "owner_handoff"


@dataclass(frozen=True)
class BotKnowledgeTransition:
    operation_id: str
    bot_pk: int
    environment: str
    app: str
    avernet_tenant: str
    before: BotKnowledgeSubject | None
    after: BotKnowledgeSubject | None

    @property
    def kind(self) -> BotKnowledgeChangeKind:
        if self.before is None:
            return BotKnowledgeChangeKind.ENTER
        if self.after is None:
            return BotKnowledgeChangeKind.EXIT
        if self.before.space_id != self.after.space_id:
            return BotKnowledgeChangeKind.MOVE
        return BotKnowledgeChangeKind.OWNER_HANDOFF

    def to_payload(self) -> dict:
        return {"version": SCHEMA_VERSION, **asdict(self)}

    @classmethod
    def from_payload(cls, raw: object) -> "BotKnowledgeTransition":
        if not isinstance(raw, dict) or set(raw) != {
            "version",
            "operation_id",
            "bot_pk",
            "environment",
            "app",
            "avernet_tenant",
            "before",
            "after",
        }:
            raise ValueError("invalid lifecycle payload")
        if type(raw["version"]) is not int or raw["version"] != SCHEMA_VERSION:
            raise ValueError("unsupported lifecycle version")
        before, after = (
            None if raw[key] is None else BotKnowledgeSubject.from_payload(raw[key])
            for key in ("before", "after")
        )
        if before == after:
            raise ValueError("lifecycle transition has no change")
        if before is not None and after is not None:
            if (before.bot_id, before.entity_id) != (after.bot_id, after.entity_id):
                raise ValueError("lifecycle stable identity changed")
        return cls(
            operation_id=_identity(raw["operation_id"]),
            bot_pk=_positive(raw["bot_pk"]),
            environment=_identity(raw["environment"]),
            app=_identity(raw["app"]),
            avernet_tenant=_identity(raw["avernet_tenant"]),
            before=before,
            after=after,
        )
