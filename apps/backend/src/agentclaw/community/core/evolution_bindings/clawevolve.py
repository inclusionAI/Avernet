"""Manual delegation contract. The server pins the strategy image."""

from agentclaw.community.core.evolution_catalog.protocols import (
    PinnedRelease,
    PluginSelection,
)
from avernet_evolution.core.evolution_strategy.params_schema import validate

STRATEGY = "clawevolve/bot-evolution@2.1.1"
EVALUATOR = "clawevolve/native-bench@1.0.0"
PROFILE = "clawevolve-delegate@1"


def selection(image: str) -> PluginSelection:
    # Native Bench runs inside ClawEvolve, without a separate evaluator image.
    return PluginSelection(PinnedRelease(STRATEGY, image), PinnedRelease(EVALUATOR, ""))


def normalize_pins(saved: dict) -> dict:
    """Read existing V6 drafts without changing their pinned strategy digest."""
    if (
        isinstance(saved, dict)
        and saved.get("executor") == "clawevolve"
        and saved.get("evaluator") == {"ref": EVALUATOR}
    ):
        saved = saved.copy()
        del saved["executor"]
        saved["evaluator"] = {"ref": EVALUATOR, "image": ""}
    return saved


def reserved(binding: dict) -> bool:
    return (
        binding["strategy"] == STRATEGY
        or binding["evaluator"] == EVALUATOR
        or binding["verification_profile"] == PROFILE
    )


def validate_native(binding: dict, schema: dict | None) -> None:
    params = binding["params"]
    budget = binding["budget"]
    if (
        binding["strategy"] != STRATEGY
        or binding["evaluator"] != EVALUATOR
        or binding["verification_profile"] != PROFILE
        or binding.get("mutation_scope") is not None
        or binding["allowed_genes"] != ["persona/SOUL.md"]
        or binding.get("auto_promote_ceiling") is not None
        or not schema
        or validate(params, schema)
        or budget["max_wall_clock_s"] > 10800
    ):
        raise ValueError("invalid ClawEvolve manual binding")
    # Retain strict scalar inputs for existing manifests: JSON Schema accepts
    # whitespace for minLength and considers 1 and 1.0 equivalent constants.
    for name, value in params.items():
        rule = schema.get("properties", {}).get(name, {})
        if (isinstance(value, str) and not value.strip()) or (
            "const" in rule and type(value) is not type(rule["const"])
        ):
            raise ValueError("invalid delegated parameter")
