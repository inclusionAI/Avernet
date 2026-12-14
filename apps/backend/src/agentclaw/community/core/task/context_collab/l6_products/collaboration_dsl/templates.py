"""Versioned authoring data. Used by explicit installers, NEVER runtime fallback."""

from dataclasses import dataclass
from copy import deepcopy
import re

from ...errors import ContextCollabValidationError as Invalid
from ...l6_products.collaboration_runtime.program import Program, digest
from .compiler import compile_program, integer


@dataclass(frozen=True)
class CollaborationTemplate:
    template_id: str
    version: str
    origin: str
    owner_product_key: str
    dsl: str
    parameter_schema: dict
    required_capabilities: tuple[str, ...] = ()

    def __post_init__(self):
        if (
            type(self.origin) is not str
            or self.origin not in {"system", "product_custom"}
            or (self.origin == "system") != (self.owner_product_key == "")
        ):
            raise Invalid("invalid template origin/product owner combination")
        if type(self.template_id) is not str or type(self.version) is not str:
            raise Invalid("template identity/version must be strings")
        if (
            not re.fullmatch(r"[a-z][a-z0-9_.-]{0,127}", self.template_id)
            or not self.version
            or self.version == "latest"
            or len(self.version) > 64
        ):
            raise Invalid("invalid exact template identity")
        if type(self.owner_product_key) is not str or len(self.owner_product_key) > 128:
            raise Invalid("invalid template product owner")
        if (
            type(self.parameter_schema) is not dict
            or set(self.parameter_schema) - {"parameters", "variants"}
            or "parameters" not in self.parameter_schema
        ):
            raise Invalid("invalid template parameter schema")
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
        if type(self.required_capabilities) not in (tuple, list) or any(
            type(v) is not str or v not in allowed for v in self.required_capabilities
        ):
            raise Invalid("invalid template capability requirements")
        if type(self.parameter_schema["parameters"]) is not dict:
            raise Invalid("template parameters must be a mapping")
        if type(self.dsl) is not str or len(self.dsl.encode()) > 32768:
            raise Invalid("template DSL size exceeded")

    def to_dict(self):
        return {
            "schema": "context-collab/template@1",
            "template_id": self.template_id,
            "version": self.version,
            "origin": self.origin,
            "owner_product_key": self.owner_product_key,
            "dsl": self.dsl,
            "parameter_schema": deepcopy(self.parameter_schema),
            "required_capabilities": list(self.required_capabilities),
        }

    @classmethod
    def from_dict(cls, data):
        if (
            type(data) is not dict
            or set(data)
            != {
                "schema",
                "template_id",
                "version",
                "origin",
                "owner_product_key",
                "dsl",
                "parameter_schema",
                "required_capabilities",
            }
            or data["schema"] != "context-collab/template@1"
        ):
            raise Invalid("invalid frozen template")
        return cls(**{k: v for k, v in data.items() if k != "schema"})

    @property
    def definition_digest(self):
        return digest(self.to_dict())

    def expand(self, supplied: dict, bindings: dict):
        schemas = self.parameter_schema["parameters"]
        if type(supplied) is not dict or set(supplied) - set(schemas):
            raise Invalid("unknown template parameter")
        values = deepcopy(supplied)
        resolving = set()

        def default(name):
            if name in values:
                return values[name]
            if name not in schemas or name in resolving:
                raise Invalid("invalid/cyclic template parameter default")
            resolving.add(name)
            rule = schemas[name]
            if "default_from" in rule:
                values[name] = deepcopy(default(rule["default_from"]))
            elif "default" in rule:
                values[name] = deepcopy(rule["default"])
            else:
                raise Invalid("missing required template parameter")
            resolving.remove(name)
            return values[name]

        for name, rule in schemas.items():
            if type(rule) is not dict or set(rule) - {
                "type",
                "default",
                "min",
                "max",
                "enum",
                "default_from",
                "when",
            }:
                raise Invalid("unsupported parameter schema")
            if "when" in rule and type(rule["when"]) is not dict:
                raise Invalid("template conditional parameter requires a mapping")
            if "when" in rule and any(
                default(key) != value for key, value in rule["when"].items()
            ):
                if name in supplied:
                    raise Invalid("parameter is not applicable to selected variant")
                continue
            default(name)
            value = values[name]
            if rule.get("type") == "integer":
                integer(value, rule.get("min", 1), rule.get("max", 32), name)
            elif rule.get("type") == "string":
                if type(value) is not str or not value:
                    raise Invalid("template parameter must be a string")
            elif rule.get("type") == "modes":
                modes = [value] if type(value) is str else value
                if (
                    type(modes) is not list
                    or not modes
                    or any(type(v) is not str or v not in rule["enum"] for v in modes)
                ):
                    raise Invalid("invalid template stage modes")
            else:
                raise Invalid("unsupported template parameter type")
            if (
                "enum" in rule
                and rule.get("type") != "modes"
                and value not in rule["enum"]
            ):
                raise Invalid("template parameter not in enum")
        source = self.dsl
        variant = self.parameter_schema.get("variants")
        for _ in range(4):
            if not variant:
                break
            if (
                type(variant) is not dict
                or set(variant) != {"parameter", "sources"}
                or values[variant["parameter"]] not in variant["sources"]
            ):
                raise Invalid("invalid template variant")
            source = variant["sources"][values[variant["parameter"]]]
            variant = source if type(source) is dict else None
        if type(source) is not str:
            raise Invalid("template variant nesting limit exceeded")
        if "quorum" in supplied and values.get("completion") != "quorum":
            raise Invalid("quorum parameter requires quorum completion")
        program = compile_program(source, bindings, values)
        capabilities = tuple(
            sorted(set(program.capabilities) | set(self.required_capabilities))
        )
        return Program(
            program.body, program.semantic_digest, capabilities, program.max_stages
        ), values


def system_templates() -> tuple[CollaborationTemplate, ...]:
    width = {
        "max_rollout_num": {"type": "integer", "default": 5, "min": 1, "max": 32},
    }
    wrapper = ", max_rollout_num=$max_rollout_num)"
    definitions = [
        (
            "workflow",
            'multi_rollout(swarm(planner="static_dag", stage_mode="single", stages=$bindings.workflow)'
            + wrapper,
            {"parameters": deepcopy(width)},
        ),
        (
            "relay_central",
            'multi_rollout(swarm(planner="agent", stage_mode=$stage_mode)' + wrapper,
            {
                "parameters": {
                    **deepcopy(width),
                    "stage_mode": {
                        "type": "modes",
                        "default": ["single", "group", "open"],
                        "enum": ["single", "group", "open"],
                    },
                }
            },
        ),
        (
            "relay_distributed",
            "multi_rollout("
            "open(min_participants=1,max_participants=1) "
            "--> swarm("
            'planner="current_worker",stage_mode=$stage_mode,max_stages=$max_stages'
            ")" + wrapper,
            {
                "parameters": {
                    **deepcopy(width),
                    "stage_mode": {
                        "type": "modes",
                        "default": ["single", "open"],
                        "enum": ["single", "open"],
                    },
                    "max_stages": {
                        "type": "integer",
                        "default": 8,
                        "min": 1,
                        "max": 100,
                    },
                }
            },
        ),
    ]
    definitions[2][2]["parameters"]["max_rollout_num"]["default"] = 1
    sources = {
        "single": "open(min_participants=$min_participants,max_participants=$max_participants) --> single()",
        "group": {
            "parameter": "completion",
            "sources": {
                "all": 'open(min_participants=$min_participants,max_participants=$max_participants) --> group(completion="all")',
                "quorum": 'open(min_participants=$min_participants,max_participants=$max_participants) --> group(completion="quorum",quorum=$quorum)',
            },
        },
    }
    definitions.append(
        (
            "open_discuss",
            sources["single"],
            {
                "parameters": {
                    "discussion_mode": {"type": "string", "enum": ["single", "group"]},
                    "min_participants": {"type": "integer", "min": 1, "max": 100},
                    "max_participants": {"type": "integer", "min": 1, "max": 100},
                    "completion": {
                        "type": "string",
                        "default": "all",
                        "enum": ["all", "quorum"],
                    },
                    "quorum": {
                        "type": "integer",
                        "min": 1,
                        "max": 100,
                        "when": {"completion": "quorum"},
                    },
                },
                "variants": {"parameter": "discussion_mode", "sources": sources},
            },
        )
    )
    return tuple(
        CollaborationTemplate(
            key,
            "3"
            if key == "relay_distributed"
            else "1"
            if key == "open_discuss"
            else "2",
            "system",
            "",
            source,
            schema,
        )
        for key, source, schema in definitions
    )
