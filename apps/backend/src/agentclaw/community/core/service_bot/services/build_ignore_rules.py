"""Literal artifact-relative exclusion rules shared by configuration and builds."""

import asyncio
from collections.abc import Callable
from typing import Any

from agentclaw.community.core.bot_management.engines.registry import resolve_bot_engine
from agentclaw.community.core.workspace.engine_sandbox import EngineBuildPlan, EngineSandboxProvider
from agentclaw.community.kernel.file_count import FileCountBuildPolicy

TemplateLoader = Callable[[str], dict[str, Any] | None]


async def preview_bot(bot: dict[str, Any], bot_id: str, load_template: TemplateLoader) -> dict[str, Any]:
    """Enrich the authorized repository row just as BotService does for a build."""
    if resolve_bot_engine(bot) not in ("aicoding", "claude_code") or "template_config" in bot:
        return bot
    return {**bot, "template_config": await asyncio.to_thread(load_template, bot_id)}


def build_ignore_key(env: str, entity_id: str, bot_id: str, bot: dict[str, Any], plan: EngineBuildPlan) -> dict[str, str]:
    """Only a template-driven runtime switch can have a pre-template key."""
    key = dict(env=env, entity_id=entity_id, bot_id=bot_id, engine_type=plan.engine_type)
    if plan.engine_type == "aicoding" and bot.get("template_config"):
        previous = resolve_bot_engine({**bot, "template_config": None})
        if previous == "claude_code":
            key["legacy_engine_type"] = previous
    return key


def preview_plan(provider: EngineSandboxProvider, bot: dict[str, Any]) -> EngineBuildPlan:
    """Resolve exactly the same system rules for the rule editor and preview."""
    plan = provider.get_build_plan(bot=bot)
    if plan.preview_build_excludes is not True or not bot.get("ext"):
        return plan
    from agentclaw.community.core.workspace.engines import parse_build_rsync_excludes_from_ext

    additions = parse_build_rsync_excludes_from_ext(bot["ext"])
    if not additions:
        return plan
    return provider.get_build_plan(build_rsync_excludes_append=additions, bot=bot)


def count_build_policy(provider: EngineSandboxProvider, plan: EngineBuildPlan) -> FileCountBuildPolicy:
    base_rules = set(provider.get_build_plan().rsync_excludes)
    return FileCountBuildPolicy(
        plan.engine_type, tuple(plan.rsync_excludes),
        tuple(rule for rule in plan.rsync_excludes if rule not in base_rules),
    )


def is_excluded(path: str, paths: tuple[str, ...]) -> bool:
    return any(path == rule or path.startswith(rule + "/") for rule in paths)


def extra_root_rules(paths: tuple[str, ...], root: str) -> tuple[str, ...]:
    prefix = root.rstrip("/") + "/"
    return tuple(rule[len(prefix):] for rule in paths if rule.startswith(prefix))


def validate_required_paths(paths: tuple[str, ...], build_plan: EngineBuildPlan) -> None:
    required = [build_plan.mcp_config_relpath]
    if build_plan.engine_type == "openclaw":
        required.extend([
            "openclaw.json", "openclaw_verify.json", "openclaw_online.json",
            "openclaw_eval.json",
        ])
    for path in required:
        if path and is_excluded(path, paths):
            raise ValueError(f"required_build_path:{path}")
