"""Task-config driven plan Bot that expands one requirement into candidate plans.

The plan Bot is an outbound L6 capability, not a Stage executor and not a second
workflow authority. It only proposes bounded plan texts before a Collet's
candidates exist; the durable repository still owns candidate identities,
acceptance and concurrency.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, ValidationError

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    BotRepositoryRolloutIdentity,
)
from agentclaw.community.core.task.context_collab.l5_methods.plan_bot_constants import (
    PLAN_SELECTION_REF,
)
from agentclaw.community.core.task.domain.json_extract import extract_json
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)

CONFIG_NAME = "to_do_task_plan_bot"
MAX_ROLLOUTS = 8
MAX_PLAN_TITLE = 200
MAX_PLAN_CONTENT = 16 * 1024


@dataclass(frozen=True)
class PlanLaunchConfig:
    """Validated task-level plan fan-out configuration."""

    plan_bot_id: str
    rollouts: int
    max_concurrency: int
    timeout_seconds: int = 300


class _PlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str
    content: str


class _PlanBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: str
    plans: list[_PlanItem]


def _config_int(value: object, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise Invalid(f"{CONFIG_NAME}.{name} must be an integer in {low}..{high}")
    return value


def parse_plan_config(raw: str) -> PlanLaunchConfig | None:
    """Parse the strict JSON task config; blank/missing plan_bot_id disables it."""

    if type(raw) is not str:
        raise Invalid(f"{CONFIG_NAME} must contain JSON")
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise Invalid(f"{CONFIG_NAME} must contain JSON") from None
    if type(value) is not dict:
        raise Invalid(f"{CONFIG_NAME} must be a JSON object")
    unknown = set(value) - {
        "plan_bot_id",
        "multi_rollout",
        "max_concurrency",
        "timeout_seconds",
    }
    if unknown:
        raise Invalid(f"{CONFIG_NAME} has unknown fields: {sorted(unknown)}")
    bot_id = value.get("plan_bot_id")
    if bot_id is None or (type(bot_id) is str and not bot_id.strip()):
        return None
    if type(bot_id) is not str:
        raise Invalid(f"{CONFIG_NAME}.plan_bot_id must be a string")
    text(bot_id.strip(), maximum=256)
    rollouts = _config_int(
        value.get("multi_rollout", 3), "multi_rollout", 1, MAX_ROLLOUTS
    )
    concurrency = _config_int(
        value.get("max_concurrency", rollouts),
        "max_concurrency",
        1,
        rollouts,
    )
    timeout_seconds = _config_int(
        value.get("timeout_seconds", 300), "timeout_seconds", 30, 900
    )
    return PlanLaunchConfig(bot_id.strip(), rollouts, concurrency, timeout_seconds)


def parse_stored_plan_config(raw: str) -> PlanLaunchConfig | None:
    """Decode TaskConfigService's single_string envelope before parsing.

    ``single_string`` persists ``json.dumps(value)``. A direct JSON object is
    also accepted so operator tooling and focused tests can supply the same
    inner document without double encoding.
    """

    if type(raw) is not str:
        raise Invalid(f"{CONFIG_NAME} must contain JSON")
    try:
        outer = json.loads(raw)
    except (TypeError, ValueError):
        raise Invalid(f"{CONFIG_NAME} must contain JSON") from None
    if type(outer) is str:
        return parse_plan_config(outer)
    if type(outer) is dict:
        return parse_plan_config(raw)
    raise Invalid(f"{CONFIG_NAME} must be a JSON object")


def candidate_content(title: str, content: str) -> str:
    """Stable candidate text shared by the plan Bot, storage and product title."""

    return f"方案标题：{title}\n方案内容：\n{content}"


def plan_title(content: str) -> str:
    """Read the bounded plan title back from a candidate's stored content."""

    lines = (content or "").splitlines()
    first = lines[0] if lines else ""
    prefix = "方案标题："
    title = first[len(prefix) :] if first.startswith(prefix) else first
    return title.strip()[:MAX_PLAN_TITLE] or "未命名方案"


class ProductPlanBot:
    """Resolve the configured plan Bot and obtain one bounded plan batch.

    The Bot response is untrusted. Every call validates the complete schema,
    candidate count, uniqueness and byte bounds before returning any text.
    """

    def __init__(
        self,
        configs: TaskConfigRepositoryProtocol,
        env: str,
        bot: OpenApiBotDeliveryPort | None,
        identities: BotRepositoryRolloutIdentity | None,
    ) -> None:
        self._configs, self._env = configs, env
        self._bot, self._identities = bot, identities

    def configuration(self) -> PlanLaunchConfig | None:
        row = self._configs.get_by_name(env=self._env, config_name=CONFIG_NAME)
        if row is None:
            return None
        if row.config_type != "single_string":
            raise Invalid(f"{CONFIG_NAME} requires a single_string task_config")
        return parse_stored_plan_config(row.config_value)

    async def expand(
        self,
        content: str,
        count: int,
        context: ActorContext,
        *,
        timeout_seconds: int = 300,
    ) -> tuple[str, ...]:
        config = await asyncio.to_thread(self.configuration)
        if config is None:
            raise Invalid(f"{CONFIG_NAME} is not configured")
        # The frozen Profile policy owns the rollout count for an existing
        # Profile; the task config only needs to supply the Bot and timeout.
        _config_int(count, "expand count", 1, MAX_ROLLOUTS)
        if self._bot is None or self._identities is None:
            raise Invalid("plan Bot delivery capability is not installed")
        identity = await asyncio.to_thread(
            self._identities.resolve, AgentRef("bot", config.plan_bot_id), context
        )
        prompt = _render_request(content, count)
        run = await self._bot.send_and_wait_async(
            bot_id=f"{identity.bot_id}:{identity.owner_id}",
            message=prompt,
            metadata={
                "product_capability": PLAN_SELECTION_REF,
                "lifecycle_stage": identity.lifecycle_stage,
            },
            timeout=min(timeout_seconds, config.timeout_seconds),
        )
        return _parse_batch(run, count)


def _render_request(content: str, count: int) -> str:
    return (
        "你是任务方案规划 Bot。请基于下面的需求内容，给出恰好 "
        f"{count} 个可独立执行、彼此不同的方案。\n"
        "只返回严格 JSON（不要 Markdown 代码块或额外说明），格式：\n"
        '{"schema_version":"todo-plan@1","plans":[{"title":"方案标题","content":"完整方案内容"}]}\n'
        "每个方案必须能独立完成需求；标题不超过 200 字符，内容不超过 16 KiB。\n"
        "需求内容：\n"
        f"{content}"
    )


def _parse_batch(run: dict, count: int) -> tuple[str, ...]:
    if type(run) is not dict:
        raise Invalid("plan Bot returned an invalid run result")
    if str(run.get("status") or "").upper() != "COMPLETED":
        raise Invalid("plan Bot run did not complete successfully")
    result = run.get("result")
    raw = result.get("content") if isinstance(result, dict) else result
    try:
        batch = _PlanBatch.model_validate(extract_json(raw))
    except (TypeError, ValueError, ValidationError):
        raise Invalid("plan Bot did not return a valid todo-plan@1 batch") from None
    if batch.schema_version != "todo-plan@1":
        raise Invalid("plan Bot returned an unsupported plan schema")
    if len(batch.plans) != count:
        raise Invalid(f"plan Bot must return exactly {count} plans")
    titles, bodies = set(), set()
    for item in batch.plans:
        text(item.title, maximum=MAX_PLAN_TITLE)
        text(item.content, maximum=MAX_PLAN_CONTENT)
        title = item.title.strip()
        body = item.content.strip()
        if title in titles or body in bodies:
            raise Invalid("plan Bot returned duplicate plans")
        titles.add(title)
        bodies.add(body)
    return tuple(
        candidate_content(item.title.strip(), item.content.strip())
        for item in batch.plans
    )
