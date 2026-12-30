"""Resolve bounded, per-run Bot controls independently of benchmark identity."""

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
    limits = _limits(cfg)
    require(
        isinstance(values, dict) and values.keys() <= limits.keys(),
        "invalid_run_defaults",
    )
    for section, group in values.items():
        require(
            isinstance(group, dict) and group.keys() <= limits[section].keys(),
            "invalid_" + section,
        )
        for name, value in group.items():
            low, high, _ = limits[section][name]
            require(type(value) is int and low <= value <= high, "invalid_" + section)


def resolve(cfg, info, request):
    options = {
        k: {
            name: default
            for name, (_, _, default) in group.items()
            if default is not None
        }
        for k, group in _limits(cfg).items()
    }
    evaluation = request.get("evaluation", {})
    require(isinstance(evaluation, dict), "invalid_evaluation")
    overrides = {
        "budget": request.get("budget", {}),
        "evaluation": {
            k: v for k, v in evaluation.items() if k in RETRIES or k == "timeout_s"
        },
    }
    for source in (cfg.bot_run_defaults, info.get("run_defaults", {}), overrides):
        validate_defaults(cfg, source)
        for section, group in source.items():
            options[section].update(group)
    # Only a direct request may authorize a draft write.
    delivery = request.get("delivery", {})
    require(
        isinstance(delivery, dict)
        and set(delivery) <= {"auto_apply_best_to_draft"}
        and type(delivery.get("auto_apply_best_to_draft", False)) is bool
        and ("delivery" not in request or "evaluation" in request),
        "invalid_delivery",
    )
    options["delivery"] = {
        "auto_apply_best_to_draft": delivery.get("auto_apply_best_to_draft", False)
    }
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
