"""Resolve bounded, per-run Bot controls independently of benchmark identity."""

from . import loop_policy
from .objects import require

_BUDGET = {
    "max_rounds": (1, 10, 1),
    "max_strategy_wakeups": (0, 3, 1),
    "strategy_idle_timeout_s": (30, 600, 120),
    "output_retry_count": (0, 3, 1),
}
_EVALUATION = {
    "case_timeout_s": (30, 3600, 1200),
    "case_max_retries": (0, 3, 1),
    "empty_answer_max_retries": (0, 3, 1),
    "judge_timeout_s": (10, 600, 90),
    "judge_max_retries": (0, 3, 1),
}
RETRIES = frozenset(_EVALUATION)


def _limits(cfg):
    return {
        "early_stop": loop_policy.EARLY_STOP,
        "delivery": {
            "min_judge_gain": (0, 9, 0.5),
            "min_passed_gain": loop_policy.MIN_PASSED_GAIN,
        },
        "budget": _BUDGET
        | {
            "strategy_timeout_s": (
                180,
                cfg.max_strategy_timeout_s,
                cfg.strategy_timeout_s,
            )
        },
        "evaluation": _EVALUATION | {"timeout_s": (60, 86400, None)},
    }


def validate_defaults(cfg, values):
    loop_policy.validate(_limits(cfg), values)


def resolve(cfg, info, request):
    evaluation = request.get("evaluation", {})
    require(isinstance(evaluation, dict), "invalid_evaluation")
    delivery = request.get("delivery", {})
    require(
        isinstance(delivery, dict)
        and set(delivery)
        <= {"auto_apply_best_to_draft", "min_judge_gain", "min_passed_gain"}
        and type(delivery.get("auto_apply_best_to_draft", False)) is bool
        and ("delivery" not in request or "evaluation" in request),
        "invalid_delivery",
    )
    overrides = {
        "early_stop": request.get("early_stop", {}),
        "delivery": {
            k: v for k, v in delivery.items() if k != "auto_apply_best_to_draft"
        },
        "budget": request.get("budget", {}),
        "evaluation": {
            k: v for k, v in evaluation.items() if k in RETRIES or k == "timeout_s"
        },
    }
    options = loop_policy.merge(
        _limits(cfg), cfg.bot_run_defaults, info.get("run_defaults", {}), overrides
    )
    # Only a direct request may authorize a draft write.
    options["delivery"]["auto_apply_best_to_draft"] = delivery.get(
        "auto_apply_best_to_draft", False
    )
    return options


def bind_config(config, policy):
    settings = policy["evaluation"]
    clean = {k: v for k, v in config.items() if k not in RETRIES}
    if "timeout_s" in settings:
        clean["timeout_s"] = settings["timeout_s"]
    return clean


def strategy_args(info, args, budget, manifest=None):
    # The host owns paths, identity, experience selection and resource limits.
    if not info["release_id"] or info.get("template"):
        result = {"max_agent_calls": 1 + budget["output_retry_count"]}
        if "output_retry_count" in (manifest or {}).get("params_schema", {}).get(
            "properties", {}
        ):
            result["output_retry_count"] = budget["output_retry_count"]
        return result
    properties = info["params_schema"].get("properties", {})
    reserved = {
        "agent_backend",
        "target_path",
        "allowed_genes",
        "max_agent_calls",
        "output_retry_count",
    }
    require(not reserved.intersection(args), "invalid_parameters")
    result = {
        k: v
        for k, v in args.items()
        if k in properties
        and k not in {"goal", "include_sessions", "include_feedback", "days", "limit"}
    }
    if "output_retry_count" in properties:
        result["output_retry_count"] = budget["output_retry_count"]
    return result
