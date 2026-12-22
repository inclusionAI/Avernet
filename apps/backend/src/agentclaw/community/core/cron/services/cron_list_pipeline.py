"""Batch prefetch and pipelined execution for ``CronRelayService.list_all_crons``.

Separates Phase 1 batch metadata prefetch / concurrent Caller resolution and
Phase 2+3 barrier-free expand-then-fetch scheduling from ``cron_relay.py`` so
``CronRelayService`` stays cohesive and well within module size limits.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from agentclaw.community.core.cron.protocols import DeviceBindingStatus
from agentclaw.community.core.cron.services.cron_runtime_targets import (
    CronRuntimeTarget,
    RUNTIME_DEVICE_QUERY_CONCURRENCY,
    RUNTIME_STAGE_DRAFT,
    RUNTIME_STAGE_ONLINE,
    RUNTIME_STAGE_VERIFY,
    SINGLE_INSTANCE_DEVICE_PROVIDERS,
    classify_cron_fetch_exception,
)
from agentclaw.community.core.runtime_binding.models import RuntimeBindingRequest
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.utils.io_executor import run_in_io_executor

logger = get_logger()

CRON_UNSUPPORTED_ENGINES = frozenset({"hermes"})
RUNTIME_CALLER_RESOLVE_CONCURRENCY = 8
_LIST_PUBLISH_STATUSES = (
    PublishStatus.VALIDATING.value,
    PublishStatus.SUCCESS.value,
)


def normalize_binding_id(value: Any, stage: str) -> int | None:
    """Accept positive integer IDs, including decimal strings in older records."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if len(value) <= 20 and value.isdecimal():
            value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**64:
        return value
    logger.warning("cron.list.invalid_binding stage=%s type=%s", stage, type(value).__name__)
    return None


def publish_binding_id(record: Any, stage: str) -> int | None:
    if record is None:
        return None
    ext = record.ext
    binding = ext.get("binding") if isinstance(ext, Mapping) else None
    if not isinstance(binding, Mapping):
        if binding is not None:
            logger.warning(
                "cron.list.invalid_binding_map stage=%s type=%s", stage, type(binding).__name__
            )
        return None
    return normalize_binding_id(binding.get(stage), stage)


@dataclass
class CronListRequestContext:
    """Single-request read-only prefetch snapshot for ``list_all_crons``.

    Created at the start of each ``list_all_crons`` call and discarded when the
    request returns. Never shared or cached across requests, users, or tenants.
    """

    runtime_stage: str | None = None
    publish_records: dict[tuple[int, str], Any] | None = None
    devices_by_binding: dict[int, Any] = field(default_factory=dict)
    device_errors_by_binding: dict[int, Exception] = field(default_factory=dict)
    devices_complete: bool = False
    prefetched_binding_ids: set[int] = field(default_factory=set)

    def get_device(self, binding_id: int) -> tuple[bool, Any | None, Exception | None]:
        """Return ``(known, device, error)`` for a binding within this request."""
        if binding_id in self.devices_by_binding:
            return True, self.devices_by_binding[binding_id], None
        if binding_id in self.device_errors_by_binding:
            return True, None, self.device_errors_by_binding[binding_id]
        if self.devices_complete and binding_id in self.prefetched_binding_ids:
            return True, None, None
        return False, None, None


class CronListPipelineMixin:
    """Batch prefetch and barrier-free pipelining for ``list_all_crons``."""

    def _pipeline_logger(self):
        return logger

    @staticmethod
    def _is_auto_caller_bot(bot: dict[str, Any], runtime_stage: str | None) -> bool:
        active_engine = str(bot.get("active_engine") or "").strip().lower()
        return (
            bot.get("bot_type") == "service"
            and bot.get("call_type") == "caller"
            and active_engine != "teclaw"
            and runtime_stage in (None, RUNTIME_STAGE_ONLINE)
            and active_engine not in CRON_UNSUPPORTED_ENGINES
        )

    async def _prefetch_publish_records(
        self,
        service_bots: list[dict[str, Any]],
        env: str,
        runtime_stage: str | None,
    ) -> dict[tuple[int, str], Any] | None:
        pks = list(
            dict.fromkeys(
                bot["id"] for bot in service_bots if bot.get("id") is not None
            )
        )
        if not pks:
            return {}
        batch_fn = getattr(
            self._publish_repo,
            "get_latest_by_source_bots_and_statuses",
            None,
        )
        if not callable(batch_fn):
            return None
        statuses = (
            (PublishStatus.SUCCESS.value,)
            if runtime_stage == RUNTIME_STAGE_ONLINE
            else _LIST_PUBLISH_STATUSES
        )
        try:
            records = await run_in_io_executor(
                "cron",
                batch_fn,
                pks,
                statuses,
                env,
                resolve_artifacts=False,
            )
        except Exception as exc:
            self._pipeline_logger().warning(
                "cron.list.batch_publish_prefetch_failed count=%s exception_type=%s",
                len(pks),
                type(exc).__name__,
            )
            return None
        if not isinstance(records, dict):
            return None
        return records

    async def _resolve_caller_targets_concurrent(
        self,
        caller_entries: list[tuple[int, dict[str, Any]]],
        *,
        user_id: str,
        authenticated_user_id: str | None,
    ) -> dict[int, tuple[CronRuntimeTarget | None, dict[str, Any] | None]]:
        if not caller_entries:
            return {}
        semaphore = asyncio.Semaphore(RUNTIME_CALLER_RESOLVE_CONCURRENCY)
        log = self._pipeline_logger()
        actor = authenticated_user_id or user_id

        async def resolve_one(
            index: int, bot: dict[str, Any]
        ) -> tuple[int, CronRuntimeTarget | None, dict[str, Any] | None]:
            owner = bot.get("owner_id") or user_id
            async with semaphore:
                try:
                    resolved = await run_in_io_executor(
                        "cron",
                        self._runtime_bindings.resolve,
                        RuntimeBindingRequest(
                            bot_id=bot["bot_id"],
                            owner_id=owner,
                            actor_user_id=actor,
                            stage=RUNTIME_STAGE_ONLINE,
                        ),
                    )
                except Exception as exc:
                    log.warning(
                        "cron.list.caller_unavailable bot_id=%s owner_id=%s actor_user_id=%s exception_type=%s error=%s",
                        bot["bot_id"],
                        owner,
                        actor,
                        type(exc).__name__,
                        exc,
                    )
                    return (
                        index,
                        None,
                        self._failed_target_from_values(
                            bot_id=bot["bot_id"],
                            bot_name=bot.get("bot_name", ""),
                            owner_id=owner,
                            runtime_stage=RUNTIME_STAGE_ONLINE,
                            publish_id=None,
                            reason="caller_unavailable",
                            message=str(exc),
                        ),
                    )
            log.info(
                "cron.list.caller_selected bot_id=%s owner_id=%s actor_user_id=%s binding_id=%s",
                bot["bot_id"],
                owner,
                actor,
                resolved.binding_id,
            )
            target = CronRuntimeTarget(
                bot_id=bot["bot_id"],
                bot_name=bot.get("bot_name", ""),
                owner_id=owner,
                bot_type="service",
                runtime_stage=RUNTIME_STAGE_ONLINE,
                binding_id=resolved.binding_id,
                operator_id=actor,
                authenticated_user_id=actor,
                fixed_binding=True,
                caller_binding=True,
            )
            return index, target, None

        resolved_list = await asyncio.gather(
            *(resolve_one(idx, bot) for idx, bot in caller_entries)
        )
        return {idx: (target, failed) for idx, target, failed in resolved_list}

    @staticmethod
    def _collect_candidate_binding_ids(
        bots: Sequence[dict[str, Any]],
        caller_indices: set[int],
        caller_results: dict[int, tuple[CronRuntimeTarget | None, dict[str, Any] | None]],
        publish_records: dict[tuple[int, str], Any] | None,
        runtime_stage: str | None,
    ) -> list[int]:
        candidate_ids: list[int] = []
        for idx, bot in enumerate(bots):
            if idx in caller_indices:
                caller_target, _ = caller_results.get(idx, (None, None))
                if caller_target is not None:
                    candidate_ids.append(caller_target.binding_id)
                continue
            active_engine = str(bot.get("active_engine") or "").strip().lower()
            if active_engine in CRON_UNSUPPORTED_ENGINES:
                continue
            if runtime_stage in (None, RUNTIME_STAGE_DRAFT):
                draft_binding_id = normalize_binding_id(bot.get("binding_id"), RUNTIME_STAGE_DRAFT)
                if draft_binding_id:
                    candidate_ids.append(draft_binding_id)
            if (
                publish_records is not None
                and (bot.get("bot_type") or "personal") == "service"
                and bot.get("id") is not None
            ):
                bot_pk = bot["id"]
                success = publish_records.get((bot_pk, PublishStatus.SUCCESS.value))
                if runtime_stage in (None, RUNTIME_STAGE_VERIFY):
                    validating = publish_records.get((bot_pk, PublishStatus.VALIDATING.value))
                    record = validating if validating is not None else success
                    if verify_id := publish_binding_id(record, RUNTIME_STAGE_VERIFY):
                        candidate_ids.append(verify_id)
                if runtime_stage in (None, RUNTIME_STAGE_ONLINE):
                    if online_id := publish_binding_id(success, RUNTIME_STAGE_ONLINE):
                        candidate_ids.append(online_id)
        return list(dict.fromkeys(candidate_ids))

    async def _prefetch_devices_for_bindings(
        self,
        binding_ids: Sequence[int],
    ) -> tuple[dict[int, Any], bool]:
        unique_ids = list(
            dict.fromkeys(int(bid) for bid in binding_ids if bid is not None)
        )
        if not unique_ids:
            return {}, True
        batch_fn = getattr(self._device_provider, "get_devices_by_ids", None)
        if not callable(batch_fn):
            return {}, False
        try:
            devices = await run_in_io_executor(
                "cron",
                batch_fn,
                binding_ids=unique_ids,
            )
        except Exception as exc:
            self._pipeline_logger().warning(
                "cron.list.batch_device_prefetch_failed count=%s exception_type=%s",
                len(unique_ids),
                type(exc).__name__,
            )
            return {}, False
        if not isinstance(devices, dict):
            return {}, False
        return devices, True

    def _is_single_instance_active_device(self, device: Any) -> bool:
        if self._read_field(device, "status") != DeviceBindingStatus.ACTIVE:
            return False
        provider = self._read_field(device, "device_provider")
        if isinstance(provider, str):
            provider = provider.lower()
        return provider in SINGLE_INSTANCE_DEVICE_PROVIDERS

    async def _fetch_expanded_target_for_list(
        self,
        target: CronRuntimeTarget,
        user_id: str,
        bot: dict[str, Any],
        *,
        device: Any | None = None,
    ) -> Any:
        self._pipeline_logger().debug(
            "cron.list.fetch stage=%s bot_type=%s", target.runtime_stage, target.bot_type
        )
        if target.caller_binding:
            return await self._forward_targeted_cron_request(
                bot_id=target.bot_id,
                user_id=target.owner_id,
                runtime_stage=target.runtime_stage,
                device_uuid=target.device_uuid,
                operator_id=target.operator_id,
                authenticated_user_id=target.authenticated_user_id,
                method="GET",
                path="/api/cron",
                _resolved_target=target,
                _prefetched_device=device,
                _prefetched_bot=bot,
                _use_invoke_context=True,
            )
        return await self._fetch_runtime_target_crons(
            target,
            user_id,
            device=device,
            bot=bot,
        )

    async def _expand_and_fetch_targets_pipelined(
        self,
        targets: list[tuple[CronRuntimeTarget, dict[str, Any]]],
        user_id: str,
        request_ctx: CronListRequestContext,
    ) -> tuple[list[tuple[CronRuntimeTarget, Any]], list[dict[str, Any]]]:
        """Expand each target concurrently and immediately dispatch its cron queries."""
        expand_semaphore = asyncio.Semaphore(RUNTIME_DEVICE_QUERY_CONCURRENCY)

        async def expand_and_fetch_one(
            target: CronRuntimeTarget,
            bot: dict[str, Any],
        ) -> tuple[list[tuple[CronRuntimeTarget, Any]], list[dict[str, Any]]]:
            known, cached_device, cached_err = request_ctx.get_device(target.binding_id)
            device: Any | None = None
            if known:
                if cached_err is not None:
                    return [], [
                        self._failed_target(target, "device_unavailable", str(cached_err))
                    ]
                if cached_device is None:
                    return [], [
                        self._failed_target(
                            target,
                            "device_unavailable",
                            f"binding {target.binding_id} not found",
                        )
                    ]
                device = cached_device

            # Targets that need no multi-instance expansion skip expand_semaphore.
            if target.bot_type != "service" or target.device_uuid:
                expanded_targets = [target]
                expand_failed: list[dict[str, Any]] = []
            elif device is not None and self._is_single_instance_active_device(device):
                expanded_targets = [target]
                expand_failed = []
            elif (
                device is not None
                and self._read_field(device, "status") != DeviceBindingStatus.ACTIVE
            ):
                expanded_targets, expand_failed = await self._expand_runtime_target(
                    target, device=device,
                )
            else:
                async with expand_semaphore:
                    if device is None:
                        try:
                            device = await self._read_device_off_loop(target)
                            request_ctx.devices_by_binding[target.binding_id] = device
                        except Exception as exc:
                            request_ctx.device_errors_by_binding[target.binding_id] = exc
                            return [], [
                                self._failed_target(target, "device_unavailable", str(exc))
                            ]
                    expanded_targets, expand_failed = await self._expand_runtime_target(
                        target, device=device,
                    )

            if not expanded_targets:
                return [], expand_failed

            # Dispatch all expanded instance queries immediately without waiting for other bots.
            results = await asyncio.gather(
                *(
                    self._fetch_expanded_target_for_list(
                        exp_target, user_id, bot, device=device
                    )
                    for exp_target in expanded_targets
                ),
                return_exceptions=True,
            )
            return list(zip(expanded_targets, results)), expand_failed

        per_target = await asyncio.gather(*(expand_and_fetch_one(t, bot) for t, bot in targets))
        target_results: list[tuple[CronRuntimeTarget, Any]] = []
        failed_targets: list[dict[str, Any]] = []
        for items, failed in per_target:
            target_results.extend(items)
            failed_targets.extend(failed)
        return target_results, failed_targets

    async def _run_list_all_crons_pipeline(
        self,
        bots: list[dict[str, Any]],
        *,
        user_id: str,
        bot_id: str | None,
        runtime_stage: str | None,
        authenticated_user_id: str | None,
    ) -> dict[str, Any]:
        """Run Phase 1 batch prefetch + Phase 2/3 pipelined fetch + merge."""
        total_started = monotonic()
        log = self._pipeline_logger()
        request_ctx = CronListRequestContext(runtime_stage=runtime_stage)

        caller_entries: list[tuple[int, dict[str, Any]]] = []
        service_bots_for_publish: list[dict[str, Any]] = []
        for idx, bot in enumerate(bots):
            if self._is_auto_caller_bot(bot, runtime_stage):
                caller_entries.append((idx, bot))
                continue
            active_engine = str(bot.get("active_engine") or "").strip().lower()
            if (
                active_engine not in CRON_UNSUPPORTED_ENGINES
                and (bot.get("bot_type") or "personal") == "service"
                and runtime_stage != RUNTIME_STAGE_DRAFT
            ):
                service_bots_for_publish.append(bot)

        caller_indices = {idx for idx, _ in caller_entries}
        env = get_current_env()
        publish_records, caller_results = await asyncio.gather(
            self._prefetch_publish_records(service_bots_for_publish, env, runtime_stage),
            self._resolve_caller_targets_concurrent(
                caller_entries,
                user_id=user_id,
                authenticated_user_id=authenticated_user_id,
            ),
        )
        request_ctx.publish_records = publish_records

        candidate_binding_ids = self._collect_candidate_binding_ids(
            bots, caller_indices, caller_results, publish_records, runtime_stage
        )
        devices_by_binding, devices_ok = await self._prefetch_devices_for_bindings(
            candidate_binding_ids
        )
        request_ctx.devices_by_binding = devices_by_binding
        request_ctx.prefetched_binding_ids = set(candidate_binding_ids)
        request_ctx.devices_complete = devices_ok and publish_records is not None

        targets: list[tuple[CronRuntimeTarget, dict[str, Any]]] = []
        failed_targets: list[dict[str, Any]] = []
        for idx, bot in enumerate(bots):
            if idx in caller_indices:
                caller_target, caller_failed = caller_results[idx]
                if caller_target is not None:
                    targets.append((caller_target, bot))
                elif caller_failed is not None:
                    failed_targets.append(caller_failed)
                continue
            bot_targets, bot_failed_targets = self._build_runtime_targets(
                bot, user_id, request_ctx=request_ctx
            )
            if str(bot.get("active_engine") or "").strip().lower() == "teclaw":
                log.info(
                    "cron.list.teclaw_stage_targets bot_id=%s owner_id=%s targets=%s",
                    bot["bot_id"],
                    bot.get("owner_id") or user_id,
                    [(target.runtime_stage, target.binding_id) for target in bot_targets],
                )
            # A service and a desktop Bot can share both bot_id and owner_id.
            targets.extend((target, bot) for target in bot_targets)
            failed_targets.extend(bot_failed_targets)

        if runtime_stage is not None:
            # 过滤在取数之前：范围之外的运行态既不查询也不产生失败项。
            targets = [(t, bot) for t, bot in targets if t.runtime_stage == runtime_stage]
            failed_targets = [
                t for t in failed_targets if t.get("runtime_stage") == runtime_stage
            ]

        phase1_ms = (monotonic() - total_started) * 1000
        raw_target_count = len(targets)

        pipeline_started = monotonic()
        target_results, instance_failed_targets = (
            await self._expand_and_fetch_targets_pipelined(
                targets, user_id, request_ctx
            )
        )
        failed_targets.extend(instance_failed_targets)
        pipeline_ms = (monotonic() - pipeline_started) * 1000

        all_crons: list[dict[str, Any]] = []
        seen_task_ids: set[str] = set()
        success_bots: list[str] = []
        for target, result in target_results:
            bot_id_val = target.bot_id
            if isinstance(result, Exception):
                reason, level, label = classify_cron_fetch_exception(result)
                emit = log.warning if level == "warning" else log.error
                emit(
                    "[list_all_crons] %s for bot=%s stage=%s: %s",
                    label,
                    bot_id_val,
                    target.runtime_stage,
                    result,
                )
                failed_targets.append(
                    self._failed_target(target, reason, str(result))
                )
                continue

            if result.get("success"):
                bot_crons = result.get("data", [])
                added = 0
                for cron in bot_crons:
                    task_id = cron.get("task_id") or cron.get("id")
                    dedupe_key = (
                        f"{target.bot_id}:{target.owner_id}:"
                        f"{target.runtime_stage}:{target.device_uuid or ''}:"
                        f"{task_id}"
                    )
                    if task_id and dedupe_key in seen_task_ids:
                        continue
                    if task_id:
                        seen_task_ids.add(dedupe_key)
                    self._decorate_runtime_item(cron, target)
                    all_crons.append(cron)
                    added += 1
                if added < len(bot_crons):
                    log.debug(
                        "[list_all_crons] Bot %s stage=%s: deduped %s tasks",
                        bot_id_val,
                        target.runtime_stage,
                        len(bot_crons) - added,
                    )
                success_bots.append(
                    f"{bot_id_val}:{target.runtime_stage}({added} crons)"
                )
            else:
                failed_targets.append(
                    self._failed_target(
                        target,
                        result.get("reason") or "cron_api_failed",
                        result.get("error") or result.get("message") or "cron api failed",
                    )
                )

        total_ms = (monotonic() - total_started) * 1000
        log.info(
            "cron.list.summary user_id=%s bot_id=%s runtime_stage=%s "
            "bot_count=%s raw_target_count=%s expanded_target_count=%s "
            "succeeded_count=%s failed_count=%s phase1_ms=%.1f pipeline_ms=%.1f total_ms=%.1f",
            user_id,
            bot_id or "all",
            runtime_stage,
            len(bots),
            raw_target_count,
            len(target_results),
            len(success_bots),
            len(failed_targets),
            phase1_ms,
            pipeline_ms,
            total_ms,
        )

        if failed_targets:
            log.warning(
                "[list_all_crons] Partial failure: %s succeeded, %s failed: %s",
                len(success_bots),
                len(failed_targets),
                failed_targets,
            )
        else:
            log.info(f"[list_all_crons] All {len(success_bots)} bots succeeded")

        return {
            "success": True,
            "data": all_crons,
            "total": len(all_crons),
            "failed_targets": failed_targets,
        }
