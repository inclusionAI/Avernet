"""Manual delegation contract. The server pins the strategy image."""

import hashlib
import json

STRATEGY = "clawevolve/bot-evolution@2.1.1"
EVALUATOR = "clawevolve/native-bench@1.0.0"
PROFILE = "clawevolve-delegate@1"


def pins(image: str) -> dict:
    return {
        "strategy": {"ref": STRATEGY, "image": image},
        "evaluator": {"ref": EVALUATOR},
        "executor": "clawevolve",
    }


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
