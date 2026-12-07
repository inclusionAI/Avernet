"""Authorize and count each current runtime instance independently."""
import asyncio
from dataclasses import asdict
from time import monotonic
from typing import Any

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_management.engines.registry import resolve_bot_engine
from agentclaw.community.core.engine_runtime.errors import EngineStageNotLiveError
from agentclaw.community.core.runtime_binding.errors import RuntimeBindingResolutionError
from agentclaw.community.core.runtime_binding.models import RuntimeBindingRequest, RuntimeBindingTarget
from agentclaw.community.core.workspace.constants import DEFAULT_ENGINE_TYPE
from agentclaw.community.kernel.build_ignore import (
    BuildIgnoreConfig,
    BuildIgnoreError,
    MAX_RULE_BYTES,
    normalize_build_ignore_path,
)
from agentclaw.community.kernel.file_count import (
    FileCountBinding,
    FileCountError,
    FileCountFilterSpec,
    FileCountQuery,
    safe_log_fields,
)
from agentclaw.community.log import get_logger

logger = get_logger()
INSTANCE_CONCURRENCY = 2


class FileCountService:
    def __init__(
        self,
        bots,
        runtime_bindings,
        bindings,
        permissions,
        runtime,
        env,
        build_ignore_rules=None,
        sandbox_registry=None,
    ):
        self.bots, self.runtime_bindings, self.bindings = bots, runtime_bindings, bindings
        self.permissions, self.runtime, self.env = permissions, runtime, env
        self.build_ignore_rules = build_ignore_rules
        self.sandbox_registry = sandbox_registry

    async def query(
        self, query: FileCountQuery, operator_id: str, *, is_admin: bool,
    ) -> dict[str, Any]:
        started = monotonic()
        fields = {
            **asdict(query),
            "operator_id": operator_id,
            "system": "backend",
            "direction": "inbound",
            "method": "GET",
            "route": "/api/service-bot/publish/ops/file-count",
            "ignore_engine_type": None,
            "ignore_revision": 0,
            "ignore_rule_count": 0,
            "elapsed_ms": 0,
        }
        logger.info("backend.file_count.request %s", safe_log_fields(fields))
        try:
            bot = await self._authorize(query, operator_id, is_admin)
            filter_spec = await self._resolve_filter(query, bot)
            fields.update(
                ignore_engine_type=filter_spec.ignore_engine_type,
                ignore_revision=filter_spec.ignore_revision,
                ignore_rule_count=len(filter_spec.ignore_paths),
            )
            binding, targets = await self._resolve_targets(query, bot, operator_id)
            semaphore = asyncio.Semaphore(INSTANCE_CONCURRENCY)

            async def count(target):
                async with semaphore:
                    if filter_spec.enabled:
                        return await self.runtime.query(
                            binding, target, query, operator_id, filter_spec=filter_spec,
                        )
                    return await self.runtime.query(binding, target, query, operator_id)

            results = await asyncio.gather(*(count(target) for target in targets))
            result = {
                "success": all(r["status"] == "success" for r in results),
                "scope": "current_instances",
                "stage": query.stage,
                "path": query.path,
                "request_id": query.request_id,
                "results": results,
            }
            if filter_spec.enabled:
                result.update(
                    apply_build_ignore=filter_spec.apply_build_ignore,
                    exclude_skills_local=filter_spec.exclude_skills_local,
                    ignore_engine_type=filter_spec.ignore_engine_type,
                    ignore_revision=filter_spec.ignore_revision,
                    ignore_rule_count=len(filter_spec.ignore_paths),
                )
            logger.info("backend.file_count.response %s", safe_log_fields({
                **fields, **result, "elapsed_ms": int((monotonic() - started) * 1000),
            }))
            return result
        except Exception as exc:
            # COSEC: exception text and connection credentials never enter logs.
            logger.warning("backend.file_count.failure %s", safe_log_fields({
                **fields, "status": "failed",
                "error_code": exc.code if isinstance(exc, FileCountError) else "operation_failed",
                "elapsed_ms": int((monotonic() - started) * 1000),
            }))
            raise

    async def _authorize(self, query: FileCountQuery, operator_id: str, is_admin: bool):
        if not operator_id or operator_id == "anonymous":
            raise FileCountError("permission_denied")
        bot = await asyncio.to_thread(self.bots.get_by_id_and_entity, query.bot_id, query.entity_id)
        if not bot:
            raise FileCountError("bot_not_found")
        # COSEC: entity lookup alone never authorizes runtime directory access.
        if not is_admin:
            permission = await asyncio.to_thread(
                self.permissions.get_operable_permission_level,
                bot=bot, user_id=operator_id, env=self.env,
            )
            if permission < PermissionLevel.ADMIN:
                raise FileCountError("permission_denied")
        if bot.get("bot_type") != "service":
            raise FileCountError("not_service_bot")
        return bot

    async def _resolve_filter(self, query: FileCountQuery, bot: dict[str, Any]) -> FileCountFilterSpec:
        if not query.apply_build_ignore:
            return FileCountFilterSpec(
                apply_build_ignore=False,
                exclude_skills_local=query.exclude_skills_local,
            )
        if self.build_ignore_rules is None or self.sandbox_registry is None:
            raise FileCountError("build_ignore_unavailable")
        engine_name = resolve_bot_engine(bot) or DEFAULT_ENGINE_TYPE
        try:
            provider = self.sandbox_registry.resolve(engine_name)
            plan = provider.get_build_plan(bot=bot)
        except ValueError:
            raise FileCountError("unsupported_engine") from None
        engine_type = plan.engine_type
        # Fail closed on DB I/O errors: never fall back to an empty rule set.
        config = (
            await asyncio.to_thread(
                self.build_ignore_rules.get,
                env=self.env,
                entity_id=query.entity_id,
                bot_id=query.bot_id,
                engine_type=engine_type,
            )
            or BuildIgnoreConfig()
        )
        try:
            normalized_paths = tuple(
                dict.fromkeys(normalize_build_ignore_path(item) for item in config.paths)
            )
        except (BuildIgnoreError, TypeError):
            raise FileCountError("invalid_ignore_path") from None
        if sum(len(item.encode("utf-8")) + 1 for item in normalized_paths) > MAX_RULE_BYTES:
            raise FileCountError("invalid_ignore_path")
        return FileCountFilterSpec(
            apply_build_ignore=True,
            exclude_skills_local=query.exclude_skills_local,
            ignore_paths=normalized_paths,
            ignore_revision=config.revision,
            ignore_engine_type=engine_type,
        )

    async def _resolve_targets(self, query: FileCountQuery, bot: dict[str, Any], operator_id: str):
        try:
            resolved = await asyncio.to_thread(
                self.runtime_bindings.resolve,
                RuntimeBindingRequest(bot_id=query.bot_id, owner_id=bot["owner_id"],
                                      actor_user_id=operator_id, stage=query.stage,
                                      environment=self.env, target=RuntimeBindingTarget.CALLER_SERVICE),
            )
        except (RuntimeBindingResolutionError, EngineStageNotLiveError):
            raise FileCountError("stage_not_bound") from None
        binding = await asyncio.to_thread(self.bindings.get_by_id, resolved.binding_id)
        if not binding:
            raise FileCountError("binding_conflict")
        if binding.device_provider not in {"baas", "arca"}:
            raise FileCountError("unsupported_provider")
        value = FileCountBinding(binding.id, binding.device_provider, binding.device_id)
        targets = await self.runtime.targets(value)
        if not targets:
            raise FileCountError("no_current_instances")
        return value, targets
