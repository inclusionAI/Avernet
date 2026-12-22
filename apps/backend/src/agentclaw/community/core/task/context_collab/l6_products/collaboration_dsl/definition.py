"""Strict config@3 codec, distinct from the retained @1/@2 codecs."""

from dataclasses import dataclass
import json

from ...errors import ContextCollabValidationError as Invalid
from ...l6_products.collaboration_runtime.program import (
    ENGINE,
    Program,
    canonical,
    digest,
)
from .options import selection


@dataclass(frozen=True)
class DslProductProfile:
    id: int
    name: str
    definition: str
    status: str = "ONLINE"
    description: str = ""
    schema: str = "product-profile/config@3"
    execution_engine: str = ENGINE

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "description": self.description,
            "schema": self.schema,
            "execution_engine": self.execution_engine,
            "definition": decode_definition(self.definition),
        }


def encode_definition(product_key, selected, bindings, program, template=None):
    result = {
        "schema": "product-profile/config@3",
        "execution_engine": ENGINE,
        "product_key": product_key,
        "collaboration": selection(selected, allow_internal_template=selected.get("kind") == "template"),
        "bindings": bindings,
        "resolved_definition": {"program": program.to_dict(), "template": template},
    }
    result["definition_digest"] = digest(result)
    text = canonical(result)
    if len(text.encode()) > 65535:
        raise Invalid("config@3 exceeds 65535 UTF-8 bytes")
    return text


def decode_definition(value):
    try:
        data = json.loads(value)
        if (
            set(data)
            != {
                "schema",
                "execution_engine",
                "product_key",
                "collaboration",
                "bindings",
                "resolved_definition",
                "definition_digest",
            }
            or data["schema"] != "product-profile/config@3"
            or data["execution_engine"] != ENGINE
        ):
            raise Invalid("invalid config@3 schema")
        if (
            digest({k: v for k, v in data.items() if k != "definition_digest"})
            != data["definition_digest"]
        ):
            raise Invalid("config@3 digest mismatch")
        selection(data["collaboration"], allow_internal_template=True)
        Program.from_dict(data["resolved_definition"]["program"])
        return data
    except (ValueError, TypeError, KeyError):
        raise Invalid("invalid frozen DSL definition") from None
