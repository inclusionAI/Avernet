"""L6 Relay product definition and strict YAML codec.

A Relay product configures only the goal and bounded relay options.  It has no
pre-authored stage graph and no per-stage candidate list: every leg discovers
its own next holder through the L2 query seam.  The canonical YAML is stored in
the existing Profile ``stages`` slot so the durable Profile table needs no new
column; the Relay discriminator and a dedicated profile config schema keep it
from being confused with a workflow.
"""

from __future__ import annotations

from dataclasses import dataclass

import yaml

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_profile import (
    get_profile,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_policies import (
    RelayMethodPolicy,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_profile import (
    RelayAgentQuery,
    RelayCompletionCriteria,
    RelayConfig,
)
from agentclaw.community.core.task.context_collab.l6_products.contracts import (
    MethodCompositionTemplate,
    MethodTemplate,
)

RELAY_MODE = "relay"
RELAY_SCHEMA = "context-collab/relay@1"
MAX_RELAY_YAML = 64 * 1024


def _mapping(value: object, owner: str) -> dict:
    if type(value) is not dict:
        raise Invalid(f"{owner} must be a mapping")
    return value


def _keys(
    data: dict,
    owner: str,
    *,
    required: set[str] = frozenset(),
    optional: set[str] = frozenset(),
) -> None:
    keys = set(data)
    if not required <= keys or not keys <= required | optional:
        raise Invalid(f"{owner} has unknown or missing fields")


def _string_list(value: object, owner: str, *, maximum: int = 100) -> list[str]:
    if type(value) is not list or len(value) > maximum:
        raise Invalid(f"{owner} must be a list of at most {maximum} items")
    for item in value:
        text(item, maximum=256)
    return value


def _positive_int(value: object, owner: str, *, maximum: int) -> int:
    if type(value) is not int or value < 1 or value > maximum:
        raise Invalid(f"{owner} must be an integer in 1..{maximum}")
    return value


def _parse_agent_query(value: object) -> RelayAgentQuery:
    data = _mapping(value, "relay.initial_agent_query")
    _keys(
        data,
        "relay.initial_agent_query",
        optional={
            "required_capabilities",
            "preferred_agent_tags",
            "allow_fallback",
            "max_candidates",
        },
    )
    allow_fallback = data.get("allow_fallback", True)
    if type(allow_fallback) is not bool:
        raise Invalid("relay.initial_agent_query.allow_fallback must be a boolean")
    return RelayAgentQuery(
        required_capabilities=tuple(
            _string_list(
                data.get("required_capabilities", []),
                "relay.initial_agent_query.required_capabilities",
            )
        ),
        preferred_agent_tags=tuple(
            _string_list(
                data.get("preferred_agent_tags", []),
                "relay.initial_agent_query.preferred_agent_tags",
            )
        ),
        allow_fallback=allow_fallback,
        max_candidates=_positive_int(
            data.get("max_candidates", 10),
            "relay.initial_agent_query.max_candidates",
            maximum=50,
        ),
    )


def _parse_completion(value: object) -> RelayCompletionCriteria:
    data = _mapping(value, "relay.completion_criteria")
    _keys(
        data,
        "relay.completion_criteria",
        required={"description"},
        optional={"artifact_patterns"},
    )
    text(data.get("description"), maximum=4096)
    return RelayCompletionCriteria(
        description=data["description"],
        artifact_patterns=tuple(
            _string_list(
                data.get("artifact_patterns", []),
                "relay.completion_criteria.artifact_patterns",
            )
        ),
    )


def parse_relay_config(value: object) -> RelayConfig:
    data = _mapping(value, "relay")
    _keys(
        data,
        "relay",
        optional={
            "max_legs",
            "deadline_secs",
            "leg_timeout_secs",
            "auto_terminate_on_idle_secs",
            "initial_agent_query",
            "completion_criteria",
        },
    )
    completion = data.get("completion_criteria")
    return RelayConfig(
        max_legs=_positive_int(data.get("max_legs", 10), "relay.max_legs", maximum=100),
        deadline_secs=_positive_int(
            data.get("deadline_secs", 7200), "relay.deadline_secs", maximum=604800
        ),
        leg_timeout_secs=_positive_int(
            data.get("leg_timeout_secs", 1800),
            "relay.leg_timeout_secs",
            maximum=604800,
        ),
        auto_terminate_on_idle_secs=_positive_int(
            data.get("auto_terminate_on_idle_secs", 3600),
            "relay.auto_terminate_on_idle_secs",
            maximum=604800,
        ),
        initial_agent_query=_parse_agent_query(data.get("initial_agent_query", {})),
        completion_criteria=(
            None if completion is None else _parse_completion(completion)
        ),
    )


def relay_config_to_dict(config: RelayConfig) -> dict:
    if not isinstance(config, RelayConfig):
        raise Invalid("config must be a RelayConfig")
    data: dict[str, object] = {
        "max_legs": config.max_legs,
        "deadline_secs": config.deadline_secs,
        "leg_timeout_secs": config.leg_timeout_secs,
        "auto_terminate_on_idle_secs": config.auto_terminate_on_idle_secs,
        "initial_agent_query": {
            "required_capabilities": list(
                config.initial_agent_query.required_capabilities
            ),
            "preferred_agent_tags": list(
                config.initial_agent_query.preferred_agent_tags
            ),
            "allow_fallback": config.initial_agent_query.allow_fallback,
            "max_candidates": config.initial_agent_query.max_candidates,
        },
    }
    if config.completion_criteria is not None:
        data["completion_criteria"] = {
            "description": config.completion_criteria.description,
            "artifact_patterns": list(config.completion_criteria.artifact_patterns),
        }
    return data


@dataclass(frozen=True)
class RelayProductDefinition:
    """Bounded relay options plus an optional task-authored goal.

    A reusable BotTeam Profile omits ``goal``; the actual Todo content becomes
    the goal when a Collet is created.  A standalone relay task may pin a goal
    in the Profile for convenience.
    """

    goal: str | None
    config: RelayConfig

    def __post_init__(self) -> None:
        if self.goal is not None:
            text(self.goal, maximum=32 * 1024)
        if not isinstance(self.config, RelayConfig):
            raise Invalid("relay product requires a RelayConfig")

    def to_yaml(self) -> str:
        data: dict[str, object] = {
            "mode": RELAY_MODE,
            "relay": relay_config_to_dict(self.config),
        }
        if self.goal is not None:
            data["goal"] = self.goal
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)

    @classmethod
    def from_yaml(cls, value: str) -> "RelayProductDefinition":
        return compile_relay_profile(value)


def is_relay_profile_yaml(value: object) -> bool:
    """Return True only for the explicit ``mode: relay`` profile document."""
    if not isinstance(value, str):
        return False
    try:
        data = yaml.safe_load(value)
    except (yaml.YAMLError, RecursionError, TypeError, ValueError):
        return False
    return type(data) is dict and data.get("mode") == RELAY_MODE


def compile_relay_profile(value: str) -> RelayProductDefinition:
    text(value, maximum=MAX_RELAY_YAML)
    try:
        data = yaml.safe_load(value)
    except (yaml.YAMLError, RecursionError, TypeError, ValueError):
        raise Invalid("invalid relay profile YAML") from None
    data = _mapping(data, "relay profile")
    _keys(data, "relay profile", required={"mode"}, optional={"goal", "relay"})
    if data["mode"] != RELAY_MODE:
        raise Invalid("relay profile YAML requires mode: relay")
    goal = data.get("goal")
    if goal is not None:
        text(goal, maximum=32 * 1024)
    return RelayProductDefinition(
        goal=goal,
        config=parse_relay_config(data.get("relay", {})),
    )


def default_relay_composition(config: RelayConfig) -> MethodCompositionTemplate:
    """Relay-only composition; no staged Swarm body is fabricated."""
    if not isinstance(config, RelayConfig):
        raise Invalid("relay composition requires a RelayConfig")
    return MethodCompositionTemplate(
        (
            MethodTemplate(
                get_profile("Relay", "0.1"),
                RelayMethodPolicy(config),
            ),
        )
    )
