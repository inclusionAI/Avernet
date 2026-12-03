"""Rebind application-coding bots from one domain architect bot to another."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from injector import inject

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_management.services.accs_registry_service import (
    AccsBotRegistryService,
    AccsRegistryError,
    RETRY_AFTER_ENSURE,
)
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
    BotPermissionError,
    BotServiceError,
)
from agentclaw.community.core.bot_management.services.template_service import TemplateService
from agentclaw.community.log import get_logger

logger = get_logger()


class ArchitectRebindService:
    """Bind a batch of application-coding bots to a domain architect bot."""

    @inject
    def __init__(
        self,
        repository: BotRepository,
        template_service: TemplateService,
        accs_registry: AccsBotRegistryService,
    ) -> None:
        self._repository = repository
        self._template_service = template_service
        self._accs_registry = accs_registry

    def _get_architect_domain_by_id_or_raise(self, architect_bot_id: str) -> Dict[str, Any]:
        """校验并返回 domain architect bot（仅校验存在性 + is_domain_bot，不校验 owner）。"""
        architect = self._repository.get_by_id(architect_bot_id)
        if not architect:
            raise BotNotFoundError(f"架构师 Bot 不存在: {architect_bot_id}")
        arch_ext = architect.get("ext") or {}
        if isinstance(arch_ext, str):
            try:
                arch_ext = json.loads(arch_ext)
            except (ValueError, TypeError):
                arch_ext = {}
        if not (isinstance(arch_ext, dict) and arch_ext.get("is_domain_bot") is True):
            raise BotServiceError(
                f"目标 Bot 不是架构师 Bot (is_domain_bot != true): {architect_bot_id}"
            )
        return architect

    def _get_architect_domain_or_raise(self, architect_bot_id: str, operator_id: str) -> Dict[str, Any]:
        """校验并返回 domain architect bot（owner-scoped，不存在/非本人所有 -> 403）。"""
        architect = self._repository.get_by_id_and_owner(architect_bot_id, operator_id)
        if not architect:
            raise BotPermissionError(f"架构师 Bot 不存在或非本人所有: {architect_bot_id}")
        arch_ext = architect.get("ext") or {}
        if isinstance(arch_ext, str):
            try:
                arch_ext = json.loads(arch_ext)
            except (ValueError, TypeError):
                arch_ext = {}
        if not (isinstance(arch_ext, dict) and arch_ext.get("is_domain_bot") is True):
            raise BotServiceError(
                f"目标 Bot 不是架构师 Bot (is_domain_bot != true): {architect_bot_id}"
            )
        return architect

    def _rebind_coding_bot_to_architect(
        self,
        coding_bot_id: str,
        target_architect_bot_id: str,
        operator_id: str,
        *,
        target_architect: Dict[str, Any],
    ) -> Dict[str, Any]:
        """把单个 applicationCoding bot 的 architect_bot_id 改写为目标架构师。"""
        coding_bot = self._repository.get_by_id(coding_bot_id)
        if not coding_bot:
            raise BotNotFoundError(f"应用 Coding Bot 不存在: {coding_bot_id}")
        if coding_bot.get("template_type") != "applicationCoding":
            raise BotServiceError(
                f"目标 Bot 不是应用 Coding Bot (template_type != applicationCoding): {coding_bot_id}"
            )

        template = self._template_service.get_template(coding_bot_id)
        if not template:
            raise BotServiceError(f"应用 Coding Bot 模板不存在 (ac_templates): {coding_bot_id}")
        ext = template.get("ext")
        if not isinstance(ext, dict):
            ext = {}
        previous_architect_bot_id = ext.get("architect_bot_id")
        if previous_architect_bot_id == target_architect_bot_id:
            logger.info(
                "[architect_rebind_service.rebind_architect_bot] no-op, coding bot %s already bound to %s",
                coding_bot_id, target_architect_bot_id,
            )
            return {
                "bot_id": coding_bot_id,
                "architect_bot_id": target_architect_bot_id,
                "previous_architect_bot_id": previous_architect_bot_id,
                "changed": False,
                "accs_synced": False,
            }

        new_ext = dict(ext)
        new_ext["architect_bot_id"] = target_architect_bot_id
        updated_template = self._template_service.update_template(
            coding_bot_id, new_ext, template_type="applicationCoding",
        )
        logger.info(
            "[architect_rebind_service.rebind_architect_bot] coding bot %s rebind %s -> %s by %s",
            coding_bot_id, previous_architect_bot_id, target_architect_bot_id, operator_id,
        )
        accs_synced = self._sync_rebind_to_accs(
            coding_bot_id=coding_bot_id,
            new_ext=new_ext,
            previous_architect_bot_id=previous_architect_bot_id,
            target_architect_bot_id=target_architect_bot_id,
            target_architect=target_architect,
            updated_template=updated_template,
            coding_bot_row=coding_bot,
        )
        return {
            "bot_id": coding_bot_id,
            "architect_bot_id": target_architect_bot_id,
            "previous_architect_bot_id": previous_architect_bot_id,
            "changed": True,
            "accs_synced": accs_synced,
            "template": updated_template,
        }

    def _sync_rebind_to_accs(
        self,
        *,
        coding_bot_id: str,
        new_ext: Dict[str, Any],
        previous_architect_bot_id: Optional[str],
        target_architect_bot_id: str,
        target_architect: Dict[str, Any],
        updated_template: Optional[Dict[str, Any]] = None,
        coding_bot_row: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """本地换绑成立后向 accs 受管 Team 整组原子移动（best-effort，v2）。

        应用 Bot 随队携带 ``related_bots`` 里已落地的质检子（明传
        ``role:"quality"``）——父切走后质检子留在旧队会失去任务派发上下文。
        幂等键按「排序成员集 + from→to 路由」摘要派生——同组换到不同目标
        绝不撞同 key 异内容；revision 取 ``max(bot 行, 模板行)`` 的
        ``gmt_modified`` 毫秒（同一 DB 时钟，跨表可比；模板行刚被本次改写
        打到当前时刻 ⇒ 必然大于该 Bot 一切历史事实的 revision，重试时两行
        不变 ⇒ 同 key 同 revision 可重算）。本地提交后先复查 Bot 存活
        （见方法体交删竞态屏障），已删则跳过——注销必然胜出。

        409 ``TARGET_TEAM_MISSING``（目标队尚未建）→ 先 ``teams:ensure``
        目标架构师队，再**原 key/revision** 重试一次；``SOURCE_TEAM_MISSING``
        是源队侧事实异常，只转对账核实，绝不补建/原样空转重试；其余 accs
        错误只记 ``event=accs_move_failed``，不回滚本地、不算该条失败（本地
        ``changed=True`` 事实优先），欠账由 rebind 重放与对账收敛。返回 False
        统一表达「accs 侧未同步」：未注入/未配置 accs，或整组移动最终失败。
        """
        accs_registry = getattr(self, "_accs_registry", None)
        if accs_registry is None or not accs_registry.is_configured:
            return False
        # 交删竞态屏障：本地模板改写提交后复查 Bot 存活。若此刻已被软删：
        # 跳过移动——其 retire revision（软删时刻）晚于本次 move 的一切版本，
        # 注销必然胜出；不跳过则 move 可能以更大 revision 先达，retire 被
        # 判 STALE_CHANGE，留下已删 Bot 的成员关系。删除发生在复检之后的
        # 排序天然安全：其 revision 更大、且 accs 注销屏障拦住迟到写。
        if not self._repository.get_by_id(coding_bot_id):
            logger.info(
                "[architect_rebind_service._sync_rebind_to_accs] bot %s deleted "
                "after local rebind commit, skip accs move (retire wins)",
                coding_bot_id,
            )
            return False
        try:
            child_bot_ids = [
                str(item["bot_id"])
                for item in (new_ext.get("related_bots") or [])
                if isinstance(item, dict) and item.get("bot_id") and not item.get("pending")
            ]
            member_ids = [coding_bot_id] + child_bot_ids
            members = [{"principalRef": f"agent:{coding_bot_id}"}] + [
                {"principalRef": f"agent:{child}", "role": "quality"}
                for child in child_bot_ids
            ]
            revision = max(
                AccsBotRegistryService.revision_from_timestamp(
                    (updated_template or {}).get("gmt_modified")
                ),
                AccsBotRegistryService.revision_from_timestamp(
                    (coding_bot_row or {}).get("gmt_modified")
                ),
            )
            idempotency_key = AccsBotRegistryService.build_idempotency_key(
                "move",
                AccsBotRegistryService.build_group_fact_key(
                    member_ids,
                    route=f"{previous_architect_bot_id or ''}->{target_architect_bot_id}",
                ),
                revision,
            )
            try:
                accs_registry.change_memberships(
                    from_ref=f"agent:{previous_architect_bot_id}"
                    if previous_architect_bot_id else None,
                    to_ref=f"agent:{target_architect_bot_id}",
                    members=members,
                    idempotency_key=idempotency_key,
                    revision=revision,
                    operation="move",
                )
            except AccsRegistryError as e:
                if e.action != RETRY_AFTER_ENSURE:
                    raise
                logger.info(
                    "[architect_rebind_service._sync_rebind_to_accs] target team "
                    "%s missing, ensuring then retrying move with same idempotency "
                    "key for bot %s",
                    target_architect_bot_id, coding_bot_id,
                )
                self._ensure_target_team_to_accs(
                    accs_registry,
                    target_architect_bot_id=target_architect_bot_id,
                    target_architect=target_architect,
                )
                accs_registry.change_memberships(
                    from_ref=f"agent:{previous_architect_bot_id}"
                    if previous_architect_bot_id else None,
                    to_ref=f"agent:{target_architect_bot_id}",
                    members=members,
                    idempotency_key=idempotency_key,
                    revision=revision,
                    operation="move",
                )
            logger.info(
                "[architect_rebind_service._sync_rebind_to_accs] bot %s (+%d "
                "quality children) moved to accs team %s",
                coding_bot_id, len(child_bot_ids), target_architect_bot_id,
            )
            return True
        except Exception as e:
            logger.error(
                "event=accs_move_failed bot_id=%s from_architect=%s to_architect=%s "
                "error_type=%s error=%s",
                coding_bot_id, previous_architect_bot_id, target_architect_bot_id,
                type(e).__name__, e,
            )
            return False

    @staticmethod
    def _ensure_target_team_to_accs(
        accs_registry: AccsBotRegistryService,
        *,
        target_architect_bot_id: str,
        target_architect: Dict[str, Any],
    ) -> None:
        """目标架构师队在 accs 缺失时的兜底建队（幂等，accs 侧原样返回）。

        与主建队路径同形：初始成员携带目标架构 Bot 的真实 owner 引用
        （仅 owner，非协作者）——accs 不给已存在的队补装初始成员。
        """
        target_owner = (
            target_architect.get("owner_id")
            or target_architect.get("modifier_id")
            or ""
        )
        revision = AccsBotRegistryService.revision_from_timestamp(
            target_architect.get("gmt_modified")
        )
        accs_registry.ensure_team(
            coordinator_ref=f"agent:{target_architect_bot_id}",
            member_refs=[f"human:{target_owner}"] if target_owner else [],
            idempotency_key=AccsBotRegistryService.build_idempotency_key(
                "ensure", target_architect_bot_id, revision
            ),
            revision=revision,
        )

    def rebind_architect_bot(
        self,
        coding_bot_id: str,
        source_architect_bot_id: str,
        target_architect_bot_id: str,
        operator_id: str,
    ) -> Dict[str, Any]:
        """换绑单个应用 coding bot：源架构师 owner 校验 -> 绑定到目标架构师。"""
        if not coding_bot_id or not source_architect_bot_id or not target_architect_bot_id:
            raise BotServiceError("coding_bot_id / source_architect_bot_id / target_architect_bot_id 不能为空")
        if source_architect_bot_id == target_architect_bot_id:
            raise BotServiceError("源架构师与目标架构师不能相同")
        if coding_bot_id in (source_architect_bot_id, target_architect_bot_id):
            raise BotServiceError("coding_bot_id 不能与架构师 id 相同")
        self._get_architect_domain_or_raise(source_architect_bot_id, operator_id)
        target_architect = self._get_architect_domain_by_id_or_raise(target_architect_bot_id)
        return self._rebind_coding_bot_to_architect(
            coding_bot_id, target_architect_bot_id, operator_id,
            target_architect=target_architect,
        )

    def rebind_architect_bot_batch(
        self,
        coding_bot_ids: List[str],
        source_architect_bot_id: str,
        target_architect_bot_id: str,
        operator_id: str,
    ) -> Dict[str, Any]:
        """批量换绑：去重保序，单条失败不影响其余。"""
        if not source_architect_bot_id or not target_architect_bot_id:
            raise BotServiceError("source_architect_bot_id / target_architect_bot_id 不能为空")
        if source_architect_bot_id == target_architect_bot_id:
            raise BotServiceError("源架构师与目标架构师不能相同")
        if not coding_bot_ids:
            raise BotServiceError("coding_bot_ids 不能为空")

        seen = set()
        uniq_ids: List[str] = []
        for bid in coding_bot_ids:
            if isinstance(bid, str) and bid and bid not in seen:
                seen.add(bid)
                uniq_ids.append(bid)
        if not uniq_ids:
            raise BotServiceError("coding_bot_ids 不能为空")
        if source_architect_bot_id in seen or target_architect_bot_id in seen:
            raise BotServiceError("coding_bot_id 不能与架构师 id 相同")

        self._get_architect_domain_or_raise(source_architect_bot_id, operator_id)
        target_architect = self._get_architect_domain_by_id_or_raise(target_architect_bot_id)

        results = []
        succeeded = 0
        failed = 0
        for coding_bot_id in uniq_ids:
            try:
                one = self._rebind_coding_bot_to_architect(
                    coding_bot_id, target_architect_bot_id, operator_id,
                    target_architect=target_architect,
                )
                results.append({
                    "bot_id": coding_bot_id,
                    "success": True,
                    "changed": one.get("changed"),
                    "previous_architect_bot_id": one.get("previous_architect_bot_id"),
                    "architect_bot_id": target_architect_bot_id,
                    "accs_synced": one.get("accs_synced"),
                })
                succeeded += 1
            except BotNotFoundError as e:
                failed += 1
                results.append({
                    "bot_id": coding_bot_id, "success": False,
                    "error_code": "not_found", "message": str(e),
                })
            except BotPermissionError as e:
                failed += 1
                results.append({
                    "bot_id": coding_bot_id, "success": False,
                    "error_code": "forbidden", "message": str(e),
                })
            except BotServiceError as e:
                failed += 1
                results.append({
                    "bot_id": coding_bot_id, "success": False,
                    "error_code": "invalid", "message": str(e),
                })
            except Exception as e:
                logger.error(
                    "[architect_rebind_service.rebind_architect_bot_batch] %s failed: %s",
                    coding_bot_id, e, exc_info=True,
                )
                failed += 1
                results.append({
                    "bot_id": coding_bot_id, "success": False,
                    "error_code": "error", "message": str(e),
                })

        logger.info(
            "[architect_rebind_service.rebind_architect_bot_batch] source=%s target=%s total=%d succeeded=%d failed=%d by %s",
            source_architect_bot_id, target_architect_bot_id,
            len(uniq_ids), succeeded, failed, operator_id,
        )
        return {
            "source_architect_bot_id": source_architect_bot_id,
            "target_architect_bot_id": target_architect_bot_id,
            "results": results,
            "total": len(uniq_ids),
            "succeeded": succeeded,
            "failed": failed,
        }
