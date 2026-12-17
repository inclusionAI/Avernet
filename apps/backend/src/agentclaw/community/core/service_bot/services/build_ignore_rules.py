"""Literal artifact-relative exclusion rules shared by configuration and builds."""

import asyncio
from collections.abc import Callable
from typing import Any

from agentclaw.community.core.bot_management.engines.registry import resolve_bot_engine
from agentclaw.community.core.workspace.constants import DEFAULT_ENGINE_TYPE
from agentclaw.community.core.workspace.engine_sandbox import EngineBuildPlan, EngineSandboxRegistry
from agentclaw.community.core.workspace.engines import parse_build_rsync_excludes_from_ext
from agentclaw.community.kernel.file_count import FileCountBuildPolicy

TemplateLoader = Callable[[str], dict[str, Any] | None]


async def preview_plan(
    bot: dict[str, Any], bot_id: str, registry: EngineSandboxRegistry, load_template: TemplateLoader,
) -> tuple[EngineBuildPlan, FileCountBuildPolicy | None]:
    """Use the same resolved engine and Bot-specific rules for editing and counting."""
    engine = resolve_bot_engine(bot) or DEFAULT_ENGINE_TYPE
    if engine not in ("aicoding", "claude_code"):
        return registry.resolve(engine).get_build_plan(bot=bot), None

    if "template_config" not in bot:
        bot = {**bot, "template_config": await asyncio.to_thread(load_template, bot_id)}
        engine = resolve_bot_engine(bot) or engine
    provider = registry.resolve(engine)
    plan = provider.get_build_plan(
        bot=bot, build_rsync_excludes_append=parse_build_rsync_excludes_from_ext(bot.get("ext")),
    )
    # Fast disk uses the installed publisher's defaults plus only the Bot-specific rules.
    base = set(provider.get_build_plan().rsync_excludes)
    return plan, FileCountBuildPolicy(
        plan.engine_type, tuple(plan.rsync_excludes),
        tuple(rule for rule in plan.rsync_excludes if rule not in base),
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
