"""Transport-free, versioned execution IR. No L6 or executable Python objects."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json

from ...errors import ContextCollabValidationError as Invalid

ENGINE = "collaboration_dsl_v1"


def canonical(value) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError):
        raise Invalid("collaboration value must be bounded JSON") from None


def digest(value) -> str:
    return sha256(canonical(value).encode()).hexdigest()


def rollout_width(node: dict) -> int:
    """Preserve frozen v1 widths; newly compiled v2 uses one candidate count."""
    version = node["version"]
    if version not in {"1", "2"}:
        raise Invalid("unsupported multi_rollout method version")
    parameter = "initial_rollout_num" if version == "1" else "max_rollout_num"
    return node["params"][parameter]


@dataclass(frozen=True)
class Program:
    """Canonical IR encoded as immutable bytes; each read returns a fresh tree."""

    body: str
    semantic_digest: str
    capabilities: tuple[str, ...]
    max_stages: int
    schema: str = "context-collab/program@1"

    def node(self) -> dict:
        return json.loads(self.body)

    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "body": self.node(),
            "semantic_digest": self.semantic_digest,
            "capabilities": list(self.capabilities),
            "max_stages": self.max_stages,
        }

    @classmethod
    def from_dict(cls, value: dict) -> Program:
        if (
            type(value) is not dict
            or set(value)
            != {"schema", "body", "semantic_digest", "capabilities", "max_stages"}
            or value["schema"] != "context-collab/program@1"
        ):
            raise Invalid("unsupported collaboration program")
        allowed = {
            "task_commands",
            "dispatch",
            "skills",
            "verify",
            "schedule",
            "recruit",
            "select",
            "group",
            "plan",
            "plan_next",
            "cancel",
            "reconcile",
            "messages",
        }
        if (
            type(value["body"]) is not dict
            or type(value["capabilities"]) is not list
            or any(
                type(v) is not str or v not in allowed for v in value["capabilities"]
            )
            or type(value["max_stages"]) is not int
            or not 0 <= value["max_stages"] <= 1000
        ):
            raise Invalid("invalid collaboration program fields")
        if digest(value["body"]) != value["semantic_digest"]:
            raise Invalid("collaboration program digest mismatch")
        return cls(
            canonical(value["body"]),
            value["semantic_digest"],
            tuple(value["capabilities"]),
            value["max_stages"],
        )
