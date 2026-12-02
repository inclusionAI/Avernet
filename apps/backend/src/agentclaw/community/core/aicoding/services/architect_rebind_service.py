"""Rebind application-coding bots from one domain architect bot to another."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from injector import inject

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_management.services.accs_registry_service import (
    AccsBotRegistryService,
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
    ) -> bool:
        """本地换绑成立后向 accs 原子移动 team 归属（best-effort）。

        连带该应用 Bot ``related_bots`` 里已落地的质检子 Bot 一并移动——
        父切走后质检子留在旧 team 会立刻失去任务派发上下文。access 与
        grants 不动（accs 契约语义）。失败仅记 event=accs_rebind_failed，
        不回滚本地、不算该条失败（本地 ``changed=True`` 事实优先），
        欠账由 rebind 幂等重放与对账收敛。
        返回 False 的两种形态统一诚实表达「accs 侧未同步」：未配置 accs，
        或推送失败。
        """
        accs_registry = getattr(self, "_accs_registry", None)
        if accs_registry is None:
            return False
        try:
            child_bot_ids = [
                str(item["bot_id"])
                for item in (new_ext.get("related_bots") or [])
                if isinstance(item, dict) and item.get("bot_id") and not item.get("pending")
            ]
            return accs_registry.rebind_bot(
                bot_id=coding_bot_id,
                from_architect_bot_id=str(previous_architect_bot_id or ""),
                to_architect_bot_id=target_architect_bot_id,
                target_architect_name=target_architect.get("bot_name")
                or target_architect_bot_id,
                target_architect_owner_workno=target_architect.get("owner_id")
                or target_architect.get("modifier_id")
                or "",
                child_bot_ids=child_bot_ids,
            )
        except Exception as e:
            logger.error(
                "event=accs_rebind_failed bot_id=%s from_architect=%s to_architect=%s "
                "error_type=%s error=%s",
                coding_bot_id, previous_architect_bot_id, target_architect_bot_id,
                type(e).__name__, e,
            )
            return False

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
