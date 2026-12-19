"""Shared runtime aggregation; selection remains in the two public list methods."""
from __future__ import annotations

import asyncio
from typing import Any
from agentclaw.community.core.runtime_binding.models import RuntimeBindingRequest
from agentclaw.community.core.cron.services.cron_runtime_targets import (
    CronRuntimeTarget, RUNTIME_STAGE_ONLINE, classify_cron_fetch_exception,
)
_CRON_UNSUPPORTED_ENGINES = frozenset({"hermes"})


class CronListQueryMixin:
    async def _list_selected_crons(
        self, bots: list[dict], user_id: str, runtime_stage: str | None,
        authenticated_user_id: str | None, logger,
    ) -> dict:
        # 2. 获取每个 bot 的 runtime target，再并发获取 cron 配置列表。
        # Container-local configuration requires instance-level listing.
        targets: list[CronRuntimeTarget] = []
        failed_targets: list[dict[str, Any]] = []
        for bot in bots:
            if (
                bot.get("bot_type") == "service"
                and bot.get("call_type") == "caller"
                and str(bot.get("active_engine") or "").strip().lower() != "teclaw"
                and runtime_stage in (None, RUNTIME_STAGE_ONLINE)
                and str(bot.get("active_engine") or "").strip().lower()
                not in _CRON_UNSUPPORTED_ENGINES
            ):
                # COSEC: Caller identity comes from authentication, never the Bot owner.
                actor = authenticated_user_id or user_id
                owner = bot.get("owner_id") or user_id
                try:
                    resolved = self._runtime_bindings.resolve(
                        RuntimeBindingRequest(
                            bot_id=bot["bot_id"], owner_id=owner,
                            actor_user_id=actor, stage=RUNTIME_STAGE_ONLINE,
                        )
                    )
                except Exception as exc:
                    logger.warning(
                        "cron.list.caller_unavailable bot_id=%s owner_id=%s actor_user_id=%s exception_type=%s error=%s",
                        bot["bot_id"], owner, actor, type(exc).__name__, exc,
                    )
                    failed_targets.append(self._failed_target_from_values(
                        bot_id=bot["bot_id"], bot_name=bot.get("bot_name", ""),
                        owner_id=owner, runtime_stage=RUNTIME_STAGE_ONLINE,
                        publish_id=None, reason="caller_unavailable", message=str(exc),
                    ))
                    continue
                logger.info(
                    "cron.list.caller_selected bot_id=%s owner_id=%s actor_user_id=%s binding_id=%s",
                    bot["bot_id"], owner, actor, resolved.binding_id,
                )
                targets.append(CronRuntimeTarget(
                    bot_id=bot["bot_id"], bot_name=bot.get("bot_name", ""),
                    owner_id=owner, bot_type="service", runtime_stage=RUNTIME_STAGE_ONLINE,
                    binding_id=resolved.binding_id, operator_id=actor,
                    authenticated_user_id=actor, fixed_binding=True, caller_binding=True,
                ))
                continue
            bot_targets, bot_failed_targets = self._build_runtime_targets(bot, user_id)
            if str(bot.get("active_engine") or "").strip().lower() == "teclaw":
                logger.info(
                    "cron.list.teclaw_stage_targets bot_id=%s owner_id=%s targets=%s",
                    bot["bot_id"], bot.get("owner_id") or user_id,
                    [(target.runtime_stage, target.binding_id) for target in bot_targets],
                )
            targets.extend(bot_targets)
            failed_targets.extend(bot_failed_targets)

        if runtime_stage is not None:
            # 过滤在取数之前：范围之外的运行态既不查询也不产生失败项。
            targets = [t for t in targets if t.runtime_stage == runtime_stage]
            failed_targets = [
                t for t in failed_targets if t.get("runtime_stage") == runtime_stage
            ]

        # Tasks are container-local; query every instance so none disappear from the list.
        targets, instance_failed_targets = await self._expand_runtime_targets(targets)
        failed_targets.extend(instance_failed_targets)

        tasks = []
        for target in targets:
            if target.caller_binding:
                # The binding and membership snapshot were validated before expansion.
                task = self._forward_targeted_cron_request(
                    bot_id=target.bot_id, user_id=target.owner_id,
                    runtime_stage=target.runtime_stage, device_uuid=target.device_uuid,
                    operator_id=target.operator_id,
                    authenticated_user_id=target.authenticated_user_id,
                    method="GET", path="/api/cron", _resolved_target=target,
                )
            else:
                task = self._fetch_runtime_target_crons(target, user_id)
            tasks.append(task)

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # 3. 合并结果，添加 bot_id/bot_name/owner_id/runtime_stage
        all_crons = []
        seen_task_ids: set[str] = set()
        success_bots = []
        for target, result in zip(targets, results):
            bot_id_val = target.bot_id

            if isinstance(result, Exception):
                # 分类见 cron_runtime_targets.classify_cron_fetch_exception:
                # 超时/设备可用性失败是预期的部分失败形态,WARNING + 专用
                # reason;其余异常保持 ERROR + cron_api_failed。
                reason, level, label = classify_cron_fetch_exception(result)
                log = logger.warning if level == "warning" else logger.error
                log(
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
                    logger.debug(
                        "[list_all_crons] Bot %s stage=%s: deduped %s tasks",
                        bot_id_val,
                        target.runtime_stage,
                        len(bot_crons) - added,
                    )
                if bot_crons:
                    success_bots.append(
                        f"{bot_id_val}:{target.runtime_stage}({added} crons)"
                    )
                else:
                    success_bots.append(
                        f"{bot_id_val}:{target.runtime_stage}(0 crons)"
                    )
            else:
                failed_targets.append(
                    self._failed_target(
                        target,
                        result.get("reason") or "cron_api_failed",
                        result.get("error") or result.get("message") or "cron api failed",
                    )
                )

        if failed_targets:
            logger.warning(
                "[list_all_crons] Partial failure: %s succeeded, %s failed: %s",
                len(success_bots),
                len(failed_targets),
                failed_targets,
            )
        else:
            logger.info(f"[list_all_crons] All {len(success_bots)} bots succeeded")

        return {
            "success": True,
            "data": all_crons,
            "total": len(all_crons),
            "failed_targets": failed_targets,
        }

