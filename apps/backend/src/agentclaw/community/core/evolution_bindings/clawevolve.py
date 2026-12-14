"""V4 manual full-task contract. No executable plugin or client-selected image."""

from avernet_evolution.control_contract import StrategyCatalogItem

STRATEGY = "clawevolve/bot-evolution@2.0.0"
EVALUATOR = "clawevolve/native-bench@1.0.0"
PROFILE = "clawevolve-native@1"
PINS = {
    "strategy": {"ref": STRATEGY},
    "evaluator": {"ref": EVALUATOR},
    "executor": "clawevolve",
}
PARAMS_SCHEMA = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "minLength": 1},
        "max_rounds": {"const": 1},
    },
    "required": ["goal"],
    "additionalProperties": False,
}


def catalog_item() -> StrategyCatalogItem:
    name, version = STRATEGY.split("@")
    return StrategyCatalogItem(
        id=name,
        version=version,
        enabled=True,
        conformance="native",
        needs={},
        params_schema=PARAMS_SCHEMA,
        mutation_capability=None,
    )


def reserved(binding: dict) -> bool:
    return (
        binding["strategy"] == STRATEGY
        or binding["evaluator"] == EVALUATOR
        or binding["verification_profile"] == PROFILE
    )


def validate_native(binding: dict) -> None:
    params = binding["params"]
    goal = params.get("goal")
    budget = binding["budget"]
    if (
        binding["strategy"] != STRATEGY
        or binding["evaluator"] != EVALUATOR
        or binding["verification_profile"] != PROFILE
        or binding.get("mutation_scope") is not None
        or binding["allowed_genes"] != ["persona/SOUL.md"]
        or binding.get("auto_promote_ceiling") is not None
        or not isinstance(goal, str)
        or not goal.strip()
        or params.keys() - {"goal", "max_rounds"}
        or params.get("max_rounds", 1) != 1
        or type(params.get("max_rounds", 1)) is not int
        or budget["max_wall_clock_s"] > 10800
    ):
        raise ValueError("invalid ClawEvolve manual binding")
