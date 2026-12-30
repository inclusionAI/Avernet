"""Live service Bot authorization for submission, staging, evaluation and delivery."""

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_collaborator.protocols import (
    resolve_explicit_permission_level,
)
from agentclaw.community.core.bot_genome.models import BotRef
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.bot_management.errors import (
    BotAddressNotFoundError,
    BotLookupAmbiguousError,
)
from agentclaw.community.core.bot_management.owner_handoff.contracts import HandoffError
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)

from .objects import require, segment
from .protocols import Failure


# Self-service is a narrow run capability, not a new platform operator.
OWNER_OPERATIONS = frozenset(
    """
    tasks task compare_tasks presets preset_create preset_versions preset_save
    bot_profiles_list bot_profiles_show task_template task_preview run_create runs run events resources
    strategy_input strategy_output candidates candidate diff artifacts artifact
    cancel retry clone result review delivery apply evaluations evaluation cases
    case comparison feedback eval_cancel
""".split()
)


def owner_enabled(cfg):
    ref = cfg.self_service_bot_profile
    return bool(
        cfg.dynamic_bot_targets is True
        and cfg.temporary_bots
        and cfg.scopes.get("bot")
        and cfg.templates.get("bot")
        and isinstance(ref, str)
        and ref.startswith("bp_")
        and cfg.shared_bot_profiles.get(ref) in cfg.publishers
    )


def check_owner_capacity(ctx):
    """Called under the owner write lock after idempotent replay."""
    limit = ctx.cfg.self_service_max_active_runs
    require(
        type(limit) is int and limit > 0,
        "owner_capacity_unavailable",
        Failure.UNAVAILABLE,
    )
    active = 0
    index = 1
    while True:
        total, rows = ctx.journal.page(ctx.cfg.scopes["bot"], index, 100)
        for row in rows:
            if row["state"] in ("queued", "running") and ctx.owned(row):
                active += 1
                require(active < limit, "owner_run_limit", Failure.CONFLICT)
        if not rows or index * 100 >= total:
            return
        index += 1


def automatic_owner(ctx, request):
    cfg, owner = ctx.cfg, ctx.actor.owner
    configured = cfg.bot_strategy_sources.get(owner, cfg.strategy_identity)
    return ctx.bot_only or (
        owner_enabled(cfg)
        and isinstance(request.get("target"), dict)
        and request["target"].get("kind") == "bot"
        and (
            "strategy_ref" not in request
            or not configured
            or configured.partition(":")[2] != owner
        )
    )


def owner_request(cfg, request):
    """Fill safe defaults without granting a choice of execution principal."""
    target = request.get("target")
    require(
        isinstance(target, dict) and target.get("kind") == "bot",
        "access_denied",
        Failure.DENIED,
    )
    require(
        not set(request)
        - {
            "name",
            "strategy_ref",
            "execution_mode",
            "target",
            "params",
            "evaluation",
            "budget",
            "early_stop",
            "delivery",
        },
        "invalid_owner_request",
    )
    ref = cfg.templates["bot"]
    require(
        request.get("strategy_ref", ref) == ref, "unapproved_release", Failure.DENIED
    )
    params = request.get("params", {})
    require(
        isinstance(params, dict)
        and set(params)
        <= {
            "goal",
            "include_sessions",
            "include_feedback",
            "include_candidates",
            "candidate_history",
            "days",
            "limit",
        },
        "invalid_parameters",
    )
    mode = request.get("execution_mode", "strategy_and_eval")
    normalized = request | {
        "strategy_ref": ref,
        "execution_mode": mode,
        "target": {"allowlist": ["persona/AGENTS.md"]} | target,
        "params": {
            "goal": "Improve multi-turn instruction following and answer accuracy while preserving the Bot's existing role."
        }
        | params,
    }
    if mode == "strategy_and_eval":
        evaluation = request.get(
            "evaluation", {"profile_ref": cfg.self_service_bot_profile}
        )
        profile = (
            evaluation.get("profile_ref") if isinstance(evaluation, dict) else None
        )
        require(
            isinstance(profile, str)
            and profile.startswith("bp_")
            and cfg.shared_bot_profiles.get(profile) in cfg.publishers,
            "profile_not_active",
            Failure.DENIED,
        )
        normalized["evaluation"] = evaluation
    return normalized


def target_address(config, requested, actor):
    """Only explicit addresses can opt into live resolution. Never infer an entity from the actor."""
    require(isinstance(requested, str), "invalid_target")
    if config.dynamic_bot_targets is True and ":" in requested:
        parts = requested.split(":")
        require(len(parts) == 2, "invalid_target")
        bot, entity = map(segment, parts)
        require(
            config.bot_targets.get(requested, actor) == actor
            and requested
            not in (config.strategy_identity, *config.bot_strategy_sources.values()),
            "access_denied",
            Failure.DENIED,
        )
        return bot, entity
    choices = [
        a
        for a, o in config.bot_targets.items()
        if o == actor and requested in (a, a.split(":")[0])
    ]
    require(len(choices) == 1, "access_denied", Failure.DENIED)
    return choices[0].split(":")


def resolve_service_bot(
    spec, *, tenant, bots, collaborators, targets, executor, dynamic, sources
):
    if not tenant:
        raise PermissionError("invalid evaluation tenant")
    address = f"{spec.bot_id}:{spec.entity_id}"
    if (
        not spec.actor_id
        or address in (executor, *sources.values())
        or (address in targets and targets[address] != spec.actor_id)
        or (address not in targets and dynamic is not True)
    ):
        raise PermissionError("target Bot or operator is not admitted")
    # The environment lifecycle takes a bare id. Reject ambiguous addresses.
    try:
        ctx = BotAddressResolver(bots.get()).resolve(
            bot_id=spec.bot_id, allow_unique_bot_id=True
        )
    except (BotAddressNotFoundError, BotLookupAmbiguousError) as exc:
        raise PermissionError("target Bot unavailable") from exc
    if ctx.entity_id != spec.entity_id or (
        spec.owner_id and spec.owner_id != ctx.current_owner_id
    ):
        raise PermissionError("target Bot identity changed")
    if (
        spec.draft_only
        and (spec.include_sessions or spec.include_feedback)
        and spec.actor_id != ctx.current_owner_id
    ):
        raise PermissionError("Bot history requires owner")
    try:
        assert_bot_mutable(ctx.bot)
    except HandoffError as exc:
        raise PermissionError("target Bot unavailable during handoff") from exc
    level = resolve_explicit_permission_level(
        collaborators.get(),
        bot=ctx.bot,
        user_id=spec.actor_id,
        owner_id=ctx.current_owner_id,
    )
    if level < PermissionLevel.ADMIN:
        raise PermissionError("Bot evaluation requires owner or admin")
    if (
        ctx.bot.get("bot_type") != "service"
        or (ctx.bot.get("active_engine") or ctx.bot.get("engine_type")) != "openclaw"
    ):
        raise PermissionError("Bot evaluation requires an OpenClaw service Bot")
    return BotRef(
        bot_id=ctx.bot_id,
        entity_id=ctx.entity_id,
        owner_id=ctx.current_owner_id,
        engine_type="openclaw",
        bot_type="service",
        entity_type=ctx.bot.get("entity_type") or "staff",
    )
