"""Freeze server-owned execution inputs once. A new evaluation never re-runs the agent."""

from copy import deepcopy

from avernet_evolution.core.evolution_strategy.params_schema import validate
from avernet_evolution.core.evolution_strategy.path_glob import valid_pattern
from avernet_genome.gene_paths import split

from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)

from ..mount_loop import enqueue_mounted
from . import (
    bot_catalog,
    bot_run_policy,
    loop_policy,
    candidate_history,
    bot_profiles,
    datasets,
    feedback,
    receipts,
    scoring,
    snapshots,
)
from .cases import conditions, parse_cases
from .catalog import resolve
from .deployed_runtime import runtime_dir
from .objects import digest, encode, require
from .policy import BOT_EVALUATION_SECONDS, MountedPolicy
from .protocols import Failure, MountRuntime, Rejected, RoundJournal, RuntimeDigest
from .bot_access import owner_enabled, owner_request, target_address
from .releases import identity_owner
from .repositories import independent, resolve_independent, resolve_targets
from .strategy_wakeup import wakeup_limit
from .publication import freeze, guard_draft


def bot_options(target, args):
    require({"kind", "bot_id"} <= set(target) <= {"kind", "bot_id", "allowlist"})
    days, limit = args.get("days", 14), args.get("limit", 50)
    sessions, feedback = (
        args.get("include_sessions", False),
        args.get("include_feedback", False),
    )
    require(
        type(days) is int
        and 1 <= days <= 90
        and type(limit) is int
        and 1 <= limit <= 500
        and type(sessions) is bool
        and type(feedback) is bool,
        "invalid_experience",
    )
    options = dict(
        days=days, limit=limit, include_sessions=sessions, include_feedback=feedback
    )
    if "allowlist" in target:
        rules = target["allowlist"]
        require(isinstance(rules, list) and 1 <= len(rules) <= 64, "invalid_allowlist")
        genes = []
        for rule in rules:
            require(isinstance(rule, str) and len(rule) <= 512, "invalid_allowlist")
            if rule.startswith("glob:"):
                pattern = rule[5:]
                require(
                    valid_pattern(pattern)
                    and pattern.partition("/")[0] in {"persona", "skills", "resources"}
                    and rule not in genes,
                    "invalid_allowlist",
                )
                genes.append(rule)
                continue
            gene = rule.removesuffix("/**")
            try:
                category, parts = split(gene)
            except ValueError:
                require(False, "invalid_allowlist")
            require(
                category in {"persona", "skills", "resources"}
                and all(
                    part not in ("", ".", "..")
                    and not set("/\\\x00").intersection(part)
                    for part in parts
                )
                and gene not in genes,
                "invalid_allowlist",
            )
            genes.append(gene)
        options["allowed_genes"] = genes
    return options


def evaluation(config, kind, cfg: MountedPolicy, ctx=None):
    require(
        isinstance(config, dict) and isinstance(config.get("profile_ref"), str),
        "incompatible_profile",
    )
    if kind == "bot" and config["profile_ref"] == bot_catalog.PROFILE:
        return bot_catalog.bind(ctx, config)
    profile = cfg.profiles.get(config.get("profile_ref"))
    if profile and profile.get("mode") == scoring.MODE:
        require(kind == profile["kind"] == "repo", "incompatible_profile")
        options = scoring.settings(config, profile)
    else:
        options = None
        require(
            set(config) <= {"profile_ref", "mode", "timeout_s", "cases", "baseline_id"}
            and config.get("mode", "paired") == "paired",
            "incompatible_profile",
        )
    require(profile and profile["kind"] == kind, "incompatible_profile")
    timeout = config.get("timeout_s", profile["timeout_s"])
    maximum = profile.get("max_timeout_s", profile["timeout_s"])
    require(
        type(timeout) is int and 60 <= timeout <= maximum,
        "invalid_timeout",
    )
    require(kind == "bot" or "cases" not in config, "incompatible_profile")
    require(kind == "repo" or "baseline_id" not in config, "incompatible_profile")
    cases = parse_cases(config["cases"]) if kind == "bot" else ()
    return {
        **({"scoring": options} if options else {}),
        "evaluator_ref": profile["evaluator_ref"],
        "requested_mode": scoring.MODE if options else "paired",
        "eval_timeout_s": timeout,
        "conditions_sha256": conditions(cases)
        if cases
        else profile["conditions_sha256"],
        "bot_eval_cases": list(cases),
    }


def _bind_evaluation(ctx, kind, config):
    require(isinstance(config, dict))
    if kind != "bot":
        return config, evaluation(config, kind, ctx.cfg, ctx)
    catalog_ctx = bot_profiles.profile_context(ctx, config.get("profile_ref"))
    resolved = bot_profiles.resolve(catalog_ctx, config)
    ev = evaluation(resolved, kind, ctx.cfg, catalog_ctx)
    if catalog_ctx is not ctx:
        ev["profile_publisher"] = catalog_ctx.actor.owner
    if resolved is not config:
        profile = bot_profiles.lookup(
            catalog_ctx, ev | {"api": {"request": {"evaluation": resolved}}}
        )
        require(
            profile and config["profile_ref"] == profile["profile_id"],
            "evaluation_profile_changed",
            Failure.CONFLICT,
        )
    return resolved, ev


def candidate_id(row):
    p = row["payload"]
    if p.get("candidate") or p.get("repo_patches"):
        return (
            "cand_"
            + digest(encode([row["id"], p.get("candidate"), p.get("repo_patches")]))[
                :32
            ]
        )
    return None


def runtime_pin(runtime: MountRuntime, fallback: str) -> str:
    # A present resolver is authoritative, including its failures.
    if isinstance(runtime, RuntimeDigest):
        return runtime.runtime_digest(fallback)
    return runtime.pin(fallback)


def validate_inputs(ctx, request, info):
    cfg = ctx.cfg
    kind = request["target"]["kind"]
    is_repo = kind == "repo"
    ref, mode = request["strategy_ref"], request["execution_mode"]
    protocol = cfg.protocols[kind]
    require(info["protocol"] == protocol, "target_mismatch")
    approved = (
        ctx.registry.resolve(ref, info["digest"])
        if info["release_id"]
        else ctx.base(ref, protocol)
    )
    require(
        approved and approved.protocol == protocol,
        "unapproved_release",
        Failure.CONFLICT,
    )
    dataset = None
    if "dataset" in request:
        require(is_repo, "dataset_not_supported")
        dataset = datasets.bind(ctx, request["dataset"], approved)
    elif is_repo:
        require(
            "dataset.files@1" not in datasets.needs(ctx, approved), "dataset_required"
        )
    args = request.get("params", {})
    require(isinstance(args, dict) and len(encode(args)) <= 32768)
    history = None if is_repo else candidate_history.options(args)
    if history:
        require(
            mode == "strategy_and_eval"
            and candidate_history.CAPABILITY in datasets.needs(ctx, approved),
            "candidate_history_not_supported",
        )
    if not is_repo:
        args = {
            k: v
            for k, v in args.items()
            if k not in ("include_candidates", "candidate_history")
        }
    if "params_schema" in info:
        schema = info["params_schema"]
        # The host bounds these two selectors. Existing Bot releases may declare
        # the opt-ins without exposing the window in their immutable registration.
        if not is_repo and (
            args.get("include_sessions") or args.get("include_feedback")
        ):
            props = schema.get("properties", {})
            if "include_sessions" in props or "include_feedback" in props:
                schema = schema | {
                    "properties": {
                        "days": {"type": "integer"},
                        "limit": {"type": "integer"},
                        **props,
                    }
                }
        require(not validate(args, schema), "invalid_parameters")
    return approved, args, dataset, history


def validate_budget(ctx, budget, is_repo, mode, info, approved):
    cfg = ctx.cfg
    require(isinstance(budget, dict), "invalid_budget")
    try:
        wakes = wakeup_limit(budget)
    except ValueError as exc:
        raise Rejected(Failure.INVALID, "invalid_budget") from exc
    rounds = budget.get("max_rounds", 1)
    timeout = budget.get("strategy_timeout_s", cfg.strategy_timeout_s)
    require(
        (
            not is_repo
            or set(budget)
            <= {"strategy_timeout_s", "max_rounds", "max_strategy_wakeups"}
        )
        and type(rounds) is int
        and 1 <= rounds <= 10
        and type(timeout) is int
        and 180 <= timeout <= cfg.max_strategy_timeout_s,
        "invalid_budget",
    )
    if rounds > 1:
        needs = datasets.needs(ctx, approved)
        require(
            mode == "strategy_and_eval"
            and feedback.CAPABILITY in needs
            and (not is_repo or (info["release_id"] and "repos.readonly@1" in needs)),
            "loop_not_supported",
        )
        require(
            isinstance(ctx.journal, RoundJournal),
            "loop_journal_unavailable",
            Failure.UNAVAILABLE,
        )
    return rounds, timeout, wakes


def submit(
    ctx,
    request,
    files,
    seed,
    fingerprint,
    origin=None,
    *,
    create_pr_after_approval=False,
    standard_config=None,
):
    cfg = ctx.cfg
    require(
        set(request)
        <= set(
            "name strategy_ref release_id execution_mode target inputs dataset feedback params budget evaluation delivery early_stop".split()
        )
    )
    owner = ctx.actor.owner
    configured = cfg.bot_strategy_sources.get(owner, cfg.strategy_identity)
    automatic = ctx.bot_only or (
        owner_enabled(cfg)
        and isinstance(request.get("target"), dict)
        and request["target"].get("kind") == "bot"
        and (
            "strategy_ref" not in request
            or not configured
            or configured.partition(":")[2] != owner
        )
    )
    if automatic:
        request = owner_request(cfg, request)
    target = request["target"]
    kind = target["kind"]
    require(kind in ("repo", "bot"))
    is_repo = kind == "repo"
    mode = request["execution_mode"]
    require(
        "early_stop" not in request or mode == "strategy_and_eval",
        "invalid_early_stop",
    )
    require(
        mode in ("strategy_only", "strategy_and_eval")
        and ("evaluation" in request) == (mode == "strategy_and_eval"),
        "invalid_mode",
    )
    require(
        "delivery" not in request or mode == "strategy_and_eval", "invalid_delivery"
    )
    ref = request["strategy_ref"]
    info = resolve(ctx, ref, request.get("release_id"))
    approved, args, dataset, history = validate_inputs(ctx, request, info)
    protocol = cfg.protocols[kind]
    input_refs, manifest = ctx.objects.bindings(
        request.get("inputs", []),
        files,
        seed,
        info.get("input_schema", {}).get("required_aliases", []),
        info.get("resources"),
    )
    policy = None if is_repo else bot_run_policy.resolve(cfg, info, request)
    repo_policy = (
        loop_policy.repository(cfg, info, request)
        if is_repo and mode == "strategy_and_eval"
        else None
    )
    budget = policy["budget"] if policy else request.get("budget", {})
    if repo_policy:
        budget = budget | repo_policy["budget"]
    rounds, timeout, wakes = validate_budget(ctx, budget, is_repo, mode, info, approved)
    source = cfg.strategy_identity if is_repo else configured
    if not automatic:
        identity_owner(source, owner)
    runtime = runtime_pin(ctx.runtime, cfg.runtime_pin)
    require(
        runtime and cfg.mount_id and cfg.temporary_bots,
        "executor_unavailable",
        Failure.UNAVAILABLE,
    )
    if standard_config:
        from .task_config import project

        editable = project(
            ctx,
            standard_config,
            request,
            policy or repo_policy,
            create_pr_after_approval,
        )
    scope = cfg.scopes.get(kind)
    require(scope, "executor_unavailable", Failure.UNAVAILABLE)
    kwargs = {}
    snapshot_request = None
    if is_repo:
        if independent(target):
            require(mode == "strategy_only", "target_strategy_only")
            needs = datasets.needs(ctx, approved)
            require(
                info["release_id"] and "repos.readonly@1" in needs,
                "target_not_supported",
            )
            require("experience.tasks@1" not in needs or dataset, "dataset_required")
            snapshot_request, rules = resolve_independent(cfg.target_sources, target)
            pins = []
            kwargs["independent_targets"] = True
        else:
            source_ref, rules = resolve_targets(cfg, target)
            pins, snapshot_request = snapshots.resolve_source(ctx, source_ref)
        kwargs.update(
            repo_pins=tuple(pins),
            repo_allowlist=tuple(rules),
        )
        if info.get("template") == "repo-prompt-v1":
            params = {
                "agent_backend": "host",
                "max_agent_calls": 1,
                "arguments": args,
                "evidence_paths": ["source.md"] + [m["path"] for m in manifest],
            }
        else:
            params = args | {"agent_backend": "host", "max_agent_calls": 1}
            if not info["release_id"]:
                ctx.runtime.validate_prompt(
                    scope, params, cfg.strategy_identity, owner, rules
                )
    else:
        options = bot_options(target, args)
        requested = target["bot_id"]
        if automatic and isinstance(requested, str) and ":" not in requested:
            requested = f"{requested}:{owner}"
        bid, entity = target_address(cfg, requested, owner)
        if automatic:
            require(entity == owner, "owner_required", Failure.DENIED)
            source = f"{bid}:{entity}"
            identity_owner(source, owner)
        exp = {
            "bot_id": bid,
            "entity_id": entity,
            "owner_id": "",
            "actor_id": owner,
            "bot_type": "service",
            **options,
        }
        bot = ctx.resolve_bot(BotExperienceSnapshotSpec(**exp))
        if (
            automatic
            or policy["delivery"]["auto_apply_best_to_draft"]
            or history
            or options["include_sessions"]
            or options["include_feedback"]
        ):
            require(bot.owner_id == owner, "owner_required", Failure.DENIED)
        exp.update(owner_id=bot.owner_id, **freeze(ctx, bot, exp))
        refs = {
            ref.name: ref.revision for ref in ctx.bots.registry.get().list_refs(bot)
        }
        exp.update(
            draft_only=True,
            draft_base=refs.get("draft"),
            active_base=refs.get("active"),
        )
        require(
            exp.get("publication") or exp["active_base"] in (None, exp["revision_ref"]),
            "target_changed",
            Failure.CONFLICT,
        )
        if exp.get("publication"):
            guard_draft(ctx, bot, exp)
        kwargs.update(bot_experience=exp)
        goal = args.get("goal", "")
        if info.get("template"):
            goal = info["prompt"] + "\n" + encode(args).decode()
        require(isinstance(goal, str) and 0 < len(goal.strip()) <= 4000, "invalid_goal")
        params = {
            "agent_backend": "host",
            **bot_run_policy.strategy_args(
                info, args, budget, datasets.strategy_manifest(ctx, approved)
            ),
            "goal": goal,
            "target_path": cfg.bot_target_path,
            "days": options["days"],
            "limit": options["limit"],
            **(
                {"allowed_genes": exp["allowed_genes"]}
                if "allowed_genes" in options
                else {}
            ),
        }
    config = request.get("evaluation")
    if config is not None:
        if policy:
            config = bot_run_policy.bind_config(config, policy)
            if automatic:
                config.setdefault("timeout_s", BOT_EVALUATION_SECONDS)
        config, ev = _bind_evaluation(ctx, kind, config)
        if policy:
            policy["evaluation"]["timeout_s"] = ev["eval_timeout_s"]
        request = request | {"evaluation": config}
    else:
        ev = {
            "evaluator_ref": cfg.default_evaluator_ref(kind),
            "eval_timeout_s": 0,
            "requested_mode": "paired",
        }
    options = ev.pop("scoring", None)
    baseline = snapshots.bind_baseline(ctx, config, kwargs.get("repo_pins"))
    publisher = ev.pop("profile_publisher", None)
    plan = ev.pop("bot_plan", None)
    spec = ctx.runtime.payload(
        strategy_identity=source,
        release_protocol=protocol if ctx.registry.resolve(ref) else "",
        scope=scope,
        profile=cfg.mount_profiles[kind],
        strategy_ref=ref,
        strategy_image="",
        oss_mount_id=cfg.mount_id,
        operator=owner,
        plugin_remote_dir=approved.directory,
        plugin_sha256=approved.digest,
        runtime_overlay_sha256=runtime,
        runtime_overlay_rel_dir=runtime_dir(runtime),
        params=params,
        max_wall_clock_s=timeout,
        **kwargs,
        **ev,
    )
    if is_repo:
        request = request | {"budget": budget | {"max_strategy_wakeups": wakes}}
    if plan:
        spec["bot_plan"] = plan
        request = request | {"evaluation": bot_catalog.pinned(config, plan)}
    spec["max_rounds"] = rounds
    spec["api"] = ctx.ownership | {
        "request": request,
        "inputs": input_refs,
        "manifest": manifest,
        "release_id": info["release_id"],
        "template": info.get("template"),
        "template_sha256": info.get("template_sha256"),
        "origin": origin,
        "mode": mode,
    }
    if policy:
        spec["api"]["bot_policy"] = policy
    if standard_config:
        spec["api"]["task_config"] = editable
    if create_pr_after_approval:
        require(is_repo and repo_policy and not options, "invalid_delivery")
        spec["api"]["create_pr_after_approval"] = True
    if repo_policy:
        spec["api"]["loop_policy"] = repo_policy
        spec["api"]["approval_profile"] = cfg.approval_profiles["repo"]
    if automatic:
        spec["api"]["owner_source"] = True
        if config:
            spec["api"]["owner_profile"] = "bp_" + spec["conditions_sha256"]
    if publisher:
        spec["api"]["profile_publisher"] = publisher
        spec["api"]["shared_profile_ref"] = "bp_" + spec["conditions_sha256"]
    if history:
        spec["api"]["candidate_history"] = candidate_history.bind(ctx, spec, history)
    if not is_repo and (history or exp["include_sessions"] or exp["include_feedback"]):
        spec["api"]["experience_version"] = 1
        if not automatic and not history and not cfg.dynamic_bot_targets:
            spec["api"]["legacy_history"] = True
    if cfg.strategy_model and "models@1" in datasets.needs(ctx, approved):
        spec["api"]["strategy_model"] = cfg.strategy_model
    if options:
        spec["api"]["scoring"] = options
    expected = cfg.profiles.get((config or {}).get("profile_ref"), {}).get(
        "required_pins"
    )
    if expected:
        if snapshot_request:
            require(
                snapshot_request["ref"] == expected[cfg.repository],
                "evaluation_snapshot_mismatch",
                Failure.CONFLICT,
            )
        else:
            snapshots.check_evaluation_pins(
                expected, dict(pin.split("=", 1) for pin in spec["repo_pins"])
            )
        spec["api"]["required_pins"] = dict(expected)
    if config and is_repo:
        spec["api"]["evaluation_total"] = cfg.profiles[config["profile_ref"]]["total"]
    if "feedback" in request:
        require(not is_repo or info["release_id"], "feedback_not_supported")
        spec["api"]["feedback"] = feedback.bind(
            ctx, request["feedback"], datasets.needs(ctx, approved), kwargs
        )
    if dataset:
        spec["api"]["dataset"] = dataset
    if snapshot_request:
        spec["api"]["snapshot_request"] = snapshot_request
    if baseline:
        spec["api"]["baseline"] = baseline
    return enqueue(ctx, spec, seed, fingerprint)


def enqueue(ctx, spec, seed, fingerprint, extra=None):
    spec = receipts.freeze_paired_total(spec, ctx.cfg.profiles)
    if spec.get("bot_experience") and spec.get("bot_eval_cases"):
        bot_profiles.check_submission(ctx, spec)
    rid = enqueue_mounted(
        ctx.journal,
        spec,
        seed,
        fingerprint,
        seed,
        extra=extra,
        grace_seconds=1800
        if spec["api"].get("snapshot_request") and not spec["repo_pins"]
        else 900,
    )
    return {"run_id": rid, "status": "queued"}


def append(ctx, source, body, seed, fingerprint):
    p = source["payload"]
    require(
        "targets" not in (p["spec"]["api"].get("snapshot_request") or {}),
        "target_strategy_only",
    )
    cid = candidate_id(source)
    require(
        cid
        and source["state"] in ("completed", "failed", "expired")
        and body.get("candidate_id") == cid,
        "candidate_not_ready",
        Failure.CONFLICT,
    )
    spec = deepcopy(p["spec"])
    spec["max_rounds"] = 1
    api = spec["api"]
    api.pop("create_pr_after_approval", None)
    require(not api.get("parent_run_id"))
    config = {k: v for k, v in body.items() if k != "candidate_id"}
    kind = api["request"]["target"]["kind"]
    if kind == "bot":
        # The target profile owns its deadline. A retry supplies its own
        # frozen timeout explicitly, even when the source used a different one.
        prior = {
            k: v
            for k, v in api.get("bot_policy", {}).get("evaluation", {}).items()
            if k in bot_run_policy.RETRIES
        }
        options = bot_run_policy.resolve(
            ctx.cfg, {"run_defaults": {"evaluation": prior}}, {"evaluation": config}
        )
        api.setdefault("bot_policy", options)["evaluation"] = options["evaluation"]
        config = bot_run_policy.bind_config(config, options)
    config, ev = _bind_evaluation(ctx, kind, config)
    if kind == "bot":
        api["bot_policy"]["evaluation"]["timeout_s"] = ev["eval_timeout_s"]
    options = ev.pop("scoring", None)
    api.pop("profile_publisher", None)
    api.pop("shared_profile_ref", None)
    api.pop("owner_profile", None)
    if publisher := ev.pop("profile_publisher", None):
        api["profile_publisher"] = publisher
        api["shared_profile_ref"] = "bp_" + ev["conditions_sha256"]
    spec.pop("bot_plan", None)
    spec.update(ev)
    if "bot_plan" in ev:
        config = bot_catalog.pinned(config, ev["bot_plan"])
    if api["request"]["target"]["kind"] == "repo":
        api["evaluation_total"] = ctx.cfg.profiles[config["profile_ref"]]["total"]
    api.pop("required_pins", None)
    expected = ctx.cfg.profiles.get(config["profile_ref"], {}).get("required_pins")
    if expected:
        snapshots.check_evaluation_pins(
            expected, {k: v["sha"] for k, v in p["mount_state"]["frozen_repos"].items()}
        )
        api["required_pins"] = dict(expected)
    api.pop("baseline", None)
    api.pop("scoring", None)
    if options:
        api["scoring"] = options
    baseline = snapshots.bind_baseline(ctx, config, spec.get("repo_pins"))
    if baseline:
        require(
            {k: v["sha"] for k, v in p["mount_state"]["frozen_repos"].items()}
            == baseline["pins"],
            "baseline_snapshot_mismatch",
            Failure.CONFLICT,
        )
        api["baseline"] = baseline
    if "bot_policy" in api:
        api["bot_policy"]["delivery"] = {"auto_apply_best_to_draft": False}
        api["request"].pop("delivery", None)
    api.update(parent_run_id=source["id"], mode="evaluation", candidate_id=cid)
    api["request"]["evaluation"] = config
    data = enqueue(
        ctx,
        spec,
        seed,
        fingerprint,
        {
            "repo_patches": p.get("repo_patches", []),
            "candidate": p.get("candidate"),
            "source_frozen": p["mount_state"].get("frozen_repos", {}),
        },
    )
    return {"run_id": source["id"], "evaluation_id": data["run_id"], "status": "queued"}
