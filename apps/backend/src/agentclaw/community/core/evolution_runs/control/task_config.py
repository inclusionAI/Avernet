"""Translate versioned user settings into the existing mounted request, before admission."""

from copy import deepcopy

from avernet_evolution.core.evolution_strategy.path_glob import valid_pattern

from . import (
    bot_run_policy,
    candidate_history,
    catalog,
    datasets,
    loop_policy,
    repositories,
    snapshots,
    submissions,
)
from .bot_access import owner_request
from .objects import require, segment
from .protocols import Failure

_FIELDS = {
    "config_version",
    "name",
    "target",
    "strategy",
    "inputs",
    "evaluation",
    "budget",
    "early_stop",
    "delivery",
}
_EXPERIENCE = {
    "include_sessions",
    "include_feedback",
    "include_candidates",
    "days",
    "limit",
    "candidate_history",
}


def template(ctx, kind):
    cfg = ctx.cfg
    if isinstance(kind, str) and kind in cfg.experiment_templates:
        require(not ctx.bot_only, "access_denied", Failure.DENIED)
        return deepcopy(cfg.experiment_templates[kind])
    require(kind in ("bot", "aicoding"), "invalid_task_type")
    if kind == "bot":
        base = {
            "target": {"type": "bot", "bot_id": "", "scope": ["persona/AGENTS.md"]},
            "strategy": {
                "ref": cfg.templates["bot"],
                "goal": "在保持现有角色的前提下，提高回答准确性和多轮指令遵循能力。",
            },
            "inputs": {
                "include_sessions": False,
                "include_feedback": False,
                "include_candidates": False,
            },
            "evaluation": {
                "enabled": True,
                "profile_ref": cfg.self_service_bot_profile,
            },
        }
        defaults = bot_run_policy.resolve(cfg, {}, {})
    else:
        require(not ctx.bot_only, "access_denied", Failure.DENIED)
        require(
            cfg.repo_task_template, "task_template_unavailable", Failure.UNAVAILABLE
        )
        base = deepcopy(cfg.repo_task_template)
        defaults = loop_policy.merge(loop_policy.REPO_LIMITS, cfg.repo_run_defaults)
    host = cfg.bot_run_defaults if kind == "bot" else cfg.repo_run_defaults
    controls = {key: defaults[key] for key in ("early_stop", "delivery")}
    # Delivery intent is visible on the editable template. A partial request
    # cannot acquire write permission from a host or a strategy default.
    controls["delivery"][
        "auto_apply_best_to_draft" if kind == "bot" else "create_pr_after_approval"
    ] = True
    controls["budget"] = {"max_rounds": host.get("budget", {}).get("max_rounds", 3)}
    return {"config_version": 1, **base, **controls}


def _scope(paths, *, bot=False):
    require(
        isinstance(paths, list) and 0 < len(paths) <= (64 if bot else 512),
        "invalid_allowlist",
    )
    result = []
    for path in paths:
        require(valid_pattern(path), "invalid_allowlist")
        if bot:
            require(
                path.split("/")[0] in ("persona", "skills", "resources"),
                "invalid_allowlist",
            )
        if "*" in path:
            # Legacy fnmatch crosses directories. Tag new patterns so old SDKs cannot widen them.
            path = "glob:" + path
        require(path not in result, "invalid_allowlist")
        result.append(path)
    return result


def _repository(ctx, target, inputs, request):
    require(target.keys() <= {"type", "version", "scope"}, "invalid_repository_target")
    ref = target["version"]
    require(isinstance(ref, str) and ref, "invalid_ref")
    ref = ctx.cfg.snapshot_aliases.get(ref, ref)
    scope = target["scope"]
    require(isinstance(scope, dict) and scope, "invalid_allowlist")
    repos = [{"name": k, "ref": ref, "allowlist": _scope(v)} for k, v in scope.items()]
    request["target"] = {"kind": "repo", "repos": repos}
    _, rules = repositories.resolve_targets(ctx.cfg, request["target"])
    if ctx.cfg.normalize_task_scope:
        narrowed = ctx.cfg.normalize_task_scope(rules)
        for repo in repos:
            prefix = repo["name"] + ":"
            repo["allowlist"] = [
                rule[len(prefix) :] for rule in narrowed if rule.startswith(prefix)
            ]
        repositories.resolve_targets(ctx.cfg, request["target"])
    require(inputs.keys() <= {"dataset", "evaluation_id", "bindings"}, "invalid_inputs")
    if "dataset" in inputs:
        require(inputs["dataset"] not in (None, ""), "dataset_required")
        request["dataset"] = datasets.resolve_selector(ctx, inputs["dataset"])
    if "evaluation_id" in inputs:
        request["feedback"] = {"evaluation_id": segment(inputs["evaluation_id"])}
    if "bindings" in inputs:
        require(isinstance(inputs["bindings"], list), "invalid_inputs")
        request["inputs"] = inputs["bindings"]


def _bot(target, inputs, request):
    require(target.keys() <= {"type", "bot_id", "scope"}, "invalid_bot_target")
    require(
        isinstance(target["bot_id"], str) and target["bot_id"].strip(),
        "bot_id_required",
    )
    request["target"] = {
        "kind": "bot",
        "bot_id": target["bot_id"],
        "allowlist": _scope(target["scope"], bot=True),
    }
    args = request["params"]
    require(
        inputs.keys() <= _EXPERIENCE and not args.keys() & _EXPERIENCE, "invalid_inputs"
    )
    # Unselected inputs must not add undeclared parameters to a custom strategy.
    for key, value in inputs.items():
        if key.startswith("include_"):
            require(type(value) is bool, "invalid_inputs")
            if not value:
                continue
        args[key] = value
    candidate_history.options(args)


def normalize(ctx, body):
    require(
        type(body.get("config_version")) is int and body["config_version"] == 1,
        "invalid_config_version",
    )
    require(
        body.keys() <= _FIELDS
        and all(
            isinstance(body[k], dict) for k in body.keys() - {"config_version", "name"}
        ),
        "invalid_task_config",
    )
    kind = body.get("target", {}).get("type")
    require(kind in ("bot", "aicoding"), "invalid_task_type")
    base = template(ctx, kind)
    bot = kind == "bot"
    target = base["target"] | body["target"]
    inputs = base["inputs"] | body.get("inputs", {})
    strategy = base["strategy"] | body.get("strategy", {})
    require(
        strategy.keys() <= {"ref", "goal", "params"}
        and isinstance(strategy.get("params", {}), dict),
        "invalid_strategy",
    )
    ref = strategy["ref"]
    require(
        isinstance(ref, str) and ref.count("@") == 1 and all(ref.split("@")),
        "invalid_strategy",
    )
    if ref != base["strategy"]["ref"]:
        # A custom strategy must explicitly select the data it consumes.
        inputs = dict(body.get("inputs", {}))
        if inputs.get("dataset") == "":
            inputs.pop("dataset")
        strategy = body["strategy"]
    params = deepcopy(strategy.get("params", {}))
    if "goal" in strategy:
        goal = strategy["goal"]
        require(
            "goal" not in params
            and isinstance(goal, str)
            and 0 < len(goal.strip()) <= 4000,
            "invalid_goal",
        )
        params["goal"] = goal
    evaluation = base["evaluation"] | body.get("evaluation", {})
    enabled = evaluation.pop("enabled")
    require(type(enabled) is bool, "invalid_evaluation")
    request = {
        "strategy_ref": ref,
        "execution_mode": "strategy_and_eval" if enabled else "strategy_only",
        "params": params,
    }
    if "name" in body:
        require(
            isinstance(body["name"], str) and 0 < len(body["name"].strip()) <= 160,
            "invalid_name",
        )
        request["name"] = body["name"]
    if bot:
        _bot(target, inputs, request)
    else:
        _repository(ctx, target, inputs, request)
    budget = dict(body.get("budget", {}))
    delivery = dict(body.get("delivery", {}))
    after_review = delivery.pop("create_pr_after_approval", False)
    require(
        type(after_review) is bool
        and (not bot or "create_pr_after_approval" not in body.get("delivery", {})),
        "invalid_delivery",
    )
    if enabled:
        require(
            isinstance(evaluation.get("profile_ref"), str)
            and evaluation["profile_ref"],
            "evaluation_profile_required",
        )
        request["evaluation"] = evaluation
        if "early_stop" in body:
            request["early_stop"] = body["early_stop"]
        if "delivery" in body:
            request["delivery"] = delivery
        if after_review:
            require(
                evaluation["profile_ref"] == ctx.cfg.approval_profiles["repo"]
                and evaluation.get("mode") == "paired",
                "full_evaluation_required",
            )
            require(ctx.cfg.pr_delivery, "pr_worker_unavailable", Failure.UNAVAILABLE)
    else:
        # A disabled evaluation is always one non-delivering strategy round.
        after_review = False
        budget["max_rounds"] = 1
    request["budget"] = budget
    if ctx.bot_only:
        request = owner_request(ctx.cfg, request)
    info = catalog.resolve(ctx, ref)
    if info["release_id"]:
        request["release_id"] = info["release_id"]
    budget.setdefault(
        "max_rounds",
        info.get("run_defaults", {})
        .get("budget", {})
        .get("max_rounds", base["budget"]["max_rounds"]),
    )
    return {"request": request, "create_pr_after_approval": after_review}


def preview(ctx, body):
    task = normalize(ctx, body)
    request = task["request"]
    kind = request["target"]["kind"]
    # Read-only checks shared with submission. Live permissions, input binding
    # and published files are rechecked only by the write path.
    info = catalog.resolve(ctx, request["strategy_ref"], request.get("release_id"))
    approved, args, _, _ = submissions.validate_inputs(ctx, request, info)
    evaluation = request.get("evaluation")
    policy = None
    if kind == "bot":
        submissions.bot_options(request["target"], args)
        policy = bot_run_policy.resolve(ctx.cfg, info, request)
        if evaluation:
            evaluation = bot_run_policy.bind_config(evaluation, policy)
    else:
        ref = request["target"]["repos"][0]["ref"]
        pins, snapshot = snapshots.resolve_source(ctx, ref)
        if evaluation:
            policy = loop_policy.repository(ctx.cfg, info, request)
            expected = ctx.cfg.profiles.get(evaluation["profile_ref"], {}).get(
                "required_pins"
            )
            if expected:
                if snapshot:
                    require(
                        ref == expected[ctx.cfg.repository],
                        "evaluation_snapshot_mismatch",
                        Failure.CONFLICT,
                    )
                else:
                    snapshots.check_evaluation_pins(
                        expected, dict(pin.split("=", 1) for pin in pins)
                    )
    if evaluation:
        submissions._bind_evaluation(ctx, kind, evaluation)
    submissions.validate_budget(
        ctx,
        request["budget"],
        kind == "repo",
        request["execution_mode"],
        info,
        approved,
    )
    return project(ctx, body, request, policy, task["create_pr_after_approval"])


def project(ctx, body, request, policy, auto_pr):
    kind = request["target"]["kind"]
    evaluation = request.get("evaluation")
    # Return the same editable vocabulary. Never make clients interpret native
    # scope markers, immutable release IDs, runtime controls or worker payloads.
    resolved = deepcopy(body)
    defaults = template(ctx, body["target"]["type"])
    resolved["target"] = defaults["target"] | body["target"]
    resolved["strategy"] = {"ref": request["strategy_ref"]} | body.get("strategy", {})
    if kind == "bot":
        if "goal" in request["params"] and "goal" not in resolved["strategy"].get(
            "params", {}
        ):
            resolved["strategy"]["goal"] = request["params"]["goal"]
        resolved["inputs"] = defaults["inputs"] | body.get("inputs", {})
    else:
        resolved["inputs"] = dict(body.get("inputs", {}))
        if "dataset" in request:
            resolved["inputs"]["dataset"] = request["dataset"]
    resolved["evaluation"] = {"enabled": bool(evaluation)} | request.get(
        "evaluation", {}
    )
    resolved["budget"] = request["budget"]
    if evaluation and policy:
        resolved["early_stop"] = policy["early_stop"]
        resolved["delivery"] = dict(policy["delivery"])
    if not evaluation:
        resolved.pop("early_stop", None)
        resolved["delivery"] = {}
    if kind == "repo":
        resolved.setdefault("delivery", {})["create_pr_after_approval"] = auto_pr
    return resolved
