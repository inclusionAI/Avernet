"""Bounded, frozen controls for evaluated RSI runs. Never grant delivery privileges."""

from .objects import require


EARLY_STOP = {
    "consecutive_no_change": (1, 10, 2),
    "stop_on_all_passed": (False, True, True),
}
MIN_PASSED_GAIN = (1, 10000, 1)
REPO_LIMITS = {
    "budget": {"max_rounds": (1, 10, 1)},
    "early_stop": EARLY_STOP,
    "delivery": {
        "min_passed_gain": MIN_PASSED_GAIN,
        "max_regressions": (0, 10000, 0),
    },
}


def validate(limits, values):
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
            if name == "stop_on_all_passed":
                valid = type(value) is bool
            elif name == "min_judge_gain":
                valid = type(value) in (float, int) and low < value <= high
            else:
                valid = type(value) is int and low <= value <= high
            require(valid, "invalid_" + section)


def merge(limits, *sources):
    options = {
        k: {
            name: default
            for name, (_, _, default) in group.items()
            if default is not None
        }
        for k, group in limits.items()
    }
    for source in sources:
        validate(limits, source)
        for section, group in source.items():
            options[section].update(group)
    return options


def repository(cfg, info, request):
    budget = request.get("budget", {})
    require(isinstance(budget, dict), "invalid_budget")
    overrides = {
        "budget": {k: v for k, v in budget.items() if k == "max_rounds"},
        "early_stop": request.get("early_stop", {}),
        "delivery": request.get("delivery", {}),
    }
    defaults = info.get("run_defaults", {})
    policy = merge(REPO_LIMITS, cfg.repo_run_defaults, defaults, overrides)
    # Keep existing standalone evaluations and explicit evaluation forks independent.
    if policy["budget"]["max_rounds"] == 1 and not any(
        "early_stop" in source or "delivery" in source
        for source in (cfg.repo_run_defaults, defaults, request)
    ):
        return None
    return policy


def frozen(api):
    if api.get("mode") != "strategy_and_eval":
        return None
    if "loop_policy" in api:
        return api["loop_policy"]
    bot = api.get("bot_policy", {})
    if bot.get("early_stop"):
        return {
            "budget": {"max_rounds": bot["budget"]["max_rounds"]}
            if "budget" in bot
            else {},
            "early_stop": bot["early_stop"],
            "delivery": bot["delivery"],
        }
    return None
