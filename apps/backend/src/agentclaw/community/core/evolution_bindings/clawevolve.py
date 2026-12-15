"""Manual delegation contract. The server pins the strategy image."""

import hashlib
import json

from agentclaw.community.core.evolution_catalog.protocols import (
    PinnedRelease,
    PluginSelection,
)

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


def task_id(row: dict) -> str:
    p = row["payload"]
    fields = [p["space"], p["bot"]["owner_id"], p["bot"]["bot_id"], "run_" + row["id"]]
    return (
        "EV-RSI-"
        + hashlib.sha256(
            json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()[:24]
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
