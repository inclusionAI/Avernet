"""Optional extension to the existing two product creation methods."""

from dataclasses import dataclass
from copy import deepcopy

from ...errors import ContextCollabValidationError as Invalid
from ..collaboration_mode import mode_selection
from ...l6_products.collaboration_runtime.program import canonical


def selection(value, *, allow_internal_template=False):
    if type(value) is not dict:
        raise Invalid("collaboration selection must be an object")
    required = {"kind", "mode", "parameters"}
    if (
        value.get("kind") == "standard_mode"
        and required <= set(value)
        and set(value) == required
        and type(value["mode"]) is str
        and type(value["parameters"]) is dict
    ):
        return mode_selection(value)
    if value.get("kind") == "dsl":
        if (
            set(value) != {"kind", "language", "language_version", "source"}
            or value["language"] != "context-collab-dsl"
            or type(value["language_version"]) is not int
            or value["language_version"] != 1
            or type(value["source"]) is not str
        ):
            raise Invalid("invalid inline DSL selection")
    elif allow_internal_template and value.get("kind") == "template":
        required = {"kind", "origin", "template_id", "template_version", "parameters"}
        if not required <= set(value) or set(value) - required - {
            "template_record_id",
            "template_digest",
        }:
            raise Invalid("invalid template selection fields")
        if (
            type(value["origin"]) is not str
            or value["origin"] not in {"system", "product_custom"}
            or type(value["parameters"]) is not dict
        ):
            raise Invalid("invalid template origin/parameters")
        for key in ("template_id", "template_version"):
            if (
                type(value[key]) is not str
                or not value[key].strip()
                or value[key] == "latest"
            ):
                raise Invalid("template requires exact nonempty identity/version")
    else:
        raise Invalid("select exactly one standard mode or DSL")
    canonical(value)
    return deepcopy(value)


@dataclass(frozen=True)
class CollaborationOptions:
    selection: dict | None = None
    product_key: str | None = None
    bindings: dict | None = None
    request_id: str | None = None

    def __post_init__(self):
        if all(
            v is None
            for v in (self.selection, self.product_key, self.bindings, self.request_id)
        ):
            raise Invalid("collaboration options cannot be empty")
        if self.selection is not None:
            object.__setattr__(self, "selection", selection(self.selection))
        if self.bindings is not None:
            if (
                type(self.bindings) is not dict
                or len(canonical(self.bindings).encode()) > 32768
            ):
                raise Invalid("bindings must be a bounded JSON object")
            object.__setattr__(self, "bindings", deepcopy(self.bindings))
        for key in ("product_key", "request_id"):
            value = getattr(self, key)
            if value is not None and (
                type(value) is not str or not value.strip() or len(value) > 128
            ):
                raise Invalid(f"{key} must contain 1..128 characters")

    @classmethod
    def from_dict(cls, value):
        if type(value) is not dict or set(value) - {
            "selection",
            "product_key",
            "bindings",
            "request_id",
        }:
            raise Invalid("unknown collaboration option")
        return cls(**value)
