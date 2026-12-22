"""Publish Rollback Mixin - 回滚相关业务逻辑。

从 BotPublishService 提取的回滚功能，用于满足 Rule 9 (Single Responsibility) 的文件行数限制。
"""
import asyncio
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.publish_exceptions import (
    BotPublishServiceError,
    PublishNotFoundError,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger

if TYPE_CHECKING:
    from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowService

logger = get_logger()


class PublishRollbackMixin:
    """回滚功能 Mixin，提供 can_rollback 和 rollback_publish 方法。

    使用此 Mixin 的类必须提供：
    - _repo: BotPublishRepositoryProtocol
    - _env: str
    - _publish_flow_service_provider: Callable[[], PublishFlowService]
    - update_publish_status_with_ext() 方法
    """

    _repo: "BotPublishRepositoryProtocol"
    _env: str
    _publish_flow_service_provider: Callable[[], "PublishFlowService"]

    def can_rollback(self: "PublishRollbackMixin", publish_id: int) -> tuple[bool, str]:
        """检查发布单是否可以回滚。

        回滚条件：
        1. 发布单状态必须是 SUCCESS 或 FAILED（FAILED = 灰度在线发布失败回滚）
        2. 有上一个版本（last_pub_id > 0）
        3. 当前版本无 rollback_restored_from 标记（非通过回滚恢复）
        4. 无新版本基于当前版本（版本链未延伸）
        5. 目标版本状态与当前配对：current SUCCESS → target UPGRADED；
           current FAILED → target SUCCESS（灰度失败未触发 supersede，避免双
           SUCCESS 裂脑）或 target UPGRADED（成功发布后重启失败，supersede 已触发）
        6. 失败回滚(FAILED)要求失败前 source_status == ONLINE_PUB（online 灰度失败），
           verify 环境失败(source_status=BUILT)走 retry/reset_to_draft 不归回滚
        7. 目标版本有构建产物

        Args:
            publish_id: 发布单 ID

        Returns:
            tuple[bool, str]: (是否可以回滚, 原因)
        """
        # 1. 查询发布单
        record = self._repo.get_by_id(publish_id)
        if not record:
            return False, f"发布单不存在: publish_id={publish_id}"

        # 2. 状态校验：SUCCESS（成功回滚）或 FAILED（灰度在线失败回滚）可以回滚
        if record.status not in (PublishStatus.SUCCESS, PublishStatus.FAILED):
            return False, f"只有 SUCCESS 或 FAILED 状态的发布单可以回滚，当前状态: {record.status}"

        # 3. 版本链校验：必须有上一个版本
        if not record.last_pub_id or record.last_pub_id <= 0:
            return False, "没有可回滚的目标版本（last_pub_id 为空）"

        # 4. 当前版本未通过回滚恢复（防止连续向前回滚）
        current_ext = record.ext or {}
        if current_ext.get("rollback_restored_from"):
            return False, "当前版本是通过回滚恢复的，不能继续向前回滚"

        # 5. 检查是否有新版本基于当前版本创建（版本链已向前延伸）
        next_record = self._repo.get_by_last_pub_id(publish_id)
        if next_record:
            # 额外校验 owner_id 和 env
            if next_record.owner_id == record.owner_id and next_record.env == self._env:
                return False, f"已有新版本 v{next_record.version} 基于当前版本创建，不能回滚"

        # 6. 目标版本存在性校验
        target = self._repo.get_by_id(record.last_pub_id)
        if not target:
            return False, f"目标版本不存在: last_pub_id={record.last_pub_id}"

        # 7. 目标版本状态校验。current 与 target 状态必须配对：
        #    - 成功回滚 (current SUCCESS)：目标须 UPGRADED（被当前版本顶替过）
        #    - 灰度在线发布失败回滚 (current FAILED)：目标须 SUCCESS（发布失败未触发
        #      supersede，前驱仍 SUCCESS）——线上服务未受影响，恢复 no-op 翻转
        #    - 重启失败回滚 (current FAILED)：目标须 UPGRADED（成功发布后重启落败，
        #      supersede 已把前驱顶替离线）——恢复形状与成功回滚一致
        #    current SUCCESS 仍只配 UPGRADED：双 SUCCESS 裂脑仍被拒绝（FAILED 分支
        #    放开的是 UPGRADED，不触碰该约束）。
        if record.status == PublishStatus.SUCCESS:
            expected_targets = (PublishStatus.UPGRADED,)
        else:  # FAILED
            expected_targets = (PublishStatus.SUCCESS, PublishStatus.UPGRADED)
        if target.status not in expected_targets:
            return False, (
                f"目标版本状态不支持回滚: {target.status}，"
                f"当前 {record.status} 期望目标: "
                f"{' 或 '.join(t.value for t in expected_targets)}"
            )

        # 8. 失败回滚范围校验。verify 环境失败与 online 灰度失败的发布单都会落到
        #    FAILED,但只有 online 灰度失败适用回滚:- verify 失败失败前状态是 BUILT
        #    (verify 独立沙箱,online v1 未动),走既有 retry/reset_to_draft,不归回滚;
        #    - online 灰度失败失败前状态是 ONLINE_PUB(v2 已部分上线、部分沙箱已销毁),
        #    才能把所有实例重打回 v1。失败前状态记录在 ext.source_status。
        if record.status == PublishStatus.FAILED:
            source_status = current_ext.get("source_status")
            if source_status != PublishStatus.ONLINE_PUB.value:
                return False, (
                    f"仅 online 灰度发布失败(失败前状态 ONLINE_PUB)支持回滚,"
                    f"当前失败前状态 {source_status}(试运行失败请走 retry/reset_to_draft)"
                )

        # 9. 构建产物校验
        target_ext = target.ext or {}
        if not target_ext.get("migration_path") and not target_ext.get("config_artifact"):
            return False, "目标版本缺少构建产物，无法回滚"

        return True, "可以回滚"

    async def rollback_publish(
        self: "PublishRollbackMixin",
        publish_id: int,
        operator: str = "system",
        reason: str | None = None,
    ) -> dict:
        """回滚当前线上版本到上一个稳定版本。

        操作流程：
        1. 校验是否可以回滚（SUCCESS 或 FAILED）
        2. 将当前版本(publish_id)状态改为 DRAFT，记录 ext.rollback
        3a. 目标曾被顶替（target UPGRADED：成功回滚，或成功发布后重启落 FAILED 的
            重启失败回滚）：上一个版本(last_pub_id) UPGRADED→SUCCESS，标记
            ext.rollback_restored_from 防链式
        3b. 目标未被顶替 (current FAILED 灰度在线发布失败，target 仍 SUCCESS)：
            上一版本 SUCCESS→SUCCESS no-op，不打 rollback_restored_from（前驱
            未被顶替、从未离线）
        4. 调用 PublishFlowService.execute_rollback 执行回滚部署
           - 目标版本状态从 SUCCESS 变为 ONLINE_PUB（部署中）
           - 前端应同步 target_publish_id 的部署进度

        Args:
            publish_id: 当前发布单 ID（SUCCESS 或 FAILED 状态）
            operator: 操作者 ID
            reason: 回滚原因（可选）

        Raises:
            PublishNotFoundError: 发布单不存在
            PublishStatusInvalidError: 发布单状态不支持回滚
            BotPublishServiceError: 回滚失败
        """
        logger.info(
            f"[PublishRollbackMixin.rollback_publish] called: publish_id={publish_id}, "
            f"operator={operator}, reason={reason}"
        )

        # 1. 校验是否可以回滚
        can_rollback, rollback_reason = self.can_rollback(publish_id)
        if not can_rollback:
            raise BotPublishServiceError(f"无法回滚: {rollback_reason}")

        # 2. 查询当前发布单和目标发布单
        current_record = self._repo.get_by_id(publish_id)
        if not current_record:
            raise PublishNotFoundError(f"Publish record not found: {publish_id}")

        target_record = self._repo.get_by_id(current_record.last_pub_id)
        if not target_record:
            raise PublishNotFoundError(
                f"Target publish record not found: last_pub_id={current_record.last_pub_id}"
            )

        # A version approved for the currently bound employee may be restored;
        # a pre-binding or modified version must enter the normal approval flow.
        flow_service = self._publish_flow_service_provider()
        await asyncio.to_thread(flow_service.require_employee_approval, target_record.id)

        # 3+4. (#197) Atomically flip both records (one transaction) to avoid a
        # "half-flip" that would leave can_rollback permanently refusing. The
        # restored side's shape is decided by whether the predecessor was
        # displaced (supersede fired), not by the current record's status:
        # - 目标曾被顶替 (target UPGRADED): restore predecessor UPGRADED→SUCCESS
        #   and mark rollback_restored_from to prevent re-rolling the restored
        #   version forward again (condition 4). Covers 成功回滚 (current
        #   SUCCESS) and 重启失败回滚 (current FAILED: 正式发布成功后重启落败，
        #   demote FAILED→DRAFT) — both demote to DRAFT recording ext.rollback.
        # - 失败回滚 (current FAILED, 灰度在线失败): predecessor stays SUCCESS
        #   (no supersede fired) — the restored row is a no-op SUCCESS→SUCCESS
        #   and is NOT marked rollback_restored_from, because the predecessor
        #   was never displaced (it kept running). The failed rollback just
        #   re-deploys v1 on the predecessor's bot_uuid (execute_rollback
        #   re-uses the unchanged online binding). BaaS update_device
        #   drains/destroys/re-creates every device regardless of v2/v1/
        #   destroyed state, so no first_release fallback is needed.
        demoted_ext = current_record.ext or {}
        demoted_ext["rollback"] = {
            "rolled_back_at": datetime.now().isoformat(),
            "rolled_back_by": operator,
            "rollback_reason": reason,
            "target_publish_id": current_record.last_pub_id,
        }
        # Clear this version's online release refs before it re-enters DRAFT. The refs
        # (ext.publish.online = BaaS publish id, ext.binding.online = device binding,
        # ext.restart.online = restart workflow id) must not leak across a later
        # re-publish lifecycle — get_publish_progress reads restart-online with
        # priority over publish-online, so a surviving restart ref would keep
        # poisoning the re-advanced record's progress reads at ONLINE_PUB.
        # Only the corresponding stage slot (online) is purged; verify-slot data
        # from this record's own verify run stays.
        for section in ("publish", "restart", "binding"):
            refs = demoted_ext.get(section)
            if isinstance(refs, dict):
                refs.pop(PublishStage.ONLINE.value, None)

        demoted_from_status = PublishStatus(current_record.status).value
        restored_ext = target_record.ext or {}
        if target_record.status == PublishStatus.UPGRADED:
            # 前驱曾被顶替离线（成功回滚，或重启失败回滚）→ 真恢复 + 防链式标记
            restored_ext["rollback_restored_from"] = publish_id
            restored_from_status = PublishStatus.UPGRADED.value
            restored_to_status = PublishStatus.SUCCESS.value
        else:
            # 灰度在线失败回滚：前驱未被顶替（kept running）→ no-op 恢复，不打标记
            restored_from_status = PublishStatus.SUCCESS.value
            restored_to_status = PublishStatus.SUCCESS.value

        demoted_ok, restored_ok = self._repo.rollback_flip(
            demoted_publish_id=publish_id,
            demoted_ext=demoted_ext,
            demoted_from_status=demoted_from_status,
            demoted_to_status=PublishStatus.DRAFT.value,
            restored_publish_id=current_record.last_pub_id,
            restored_ext=restored_ext,
            restored_from_status=restored_from_status,
            restored_to_status=restored_to_status,
        )
        if not (demoted_ok and restored_ok):
            raise BotPublishServiceError(
                f"回滚状态翻转失败（并发或状态不符）: demoted_ok={demoted_ok}, "
                f"restored_ok={restored_ok}, publish_id={publish_id}"
            )
        logger.info(
            f"[rollback_publish] Atomically flipped: demoted({publish_id}) "
            f"{demoted_from_status}→DRAFT, "
            f"restored({current_record.last_pub_id}) {restored_from_status}→{restored_to_status}"
        )

        # 5. 执行回滚部署（通过 PublishFlowService）
        deploy_result = await flow_service.execute_rollback(
            current_publish_id=publish_id,
            target_publish_id=current_record.last_pub_id,
            operator=operator,
        )

        return {
            "rolled_back_publish_id": publish_id,
            "rolled_back_status": PublishStatus.DRAFT.value,
            "target_publish_id": current_record.last_pub_id,
            "target_version": target_record.version,
            # 目标版本状态已由 execute_rollback 更新为 ONLINE_PUB（部署中）
            "target_status": deploy_result.status.value if hasattr(deploy_result.status, 'value') else str(deploy_result.status),
            "deploy_status": deploy_result.status.value if hasattr(deploy_result.status, 'value') else str(deploy_result.status),
            "deploy_message": deploy_result.message,
        }
