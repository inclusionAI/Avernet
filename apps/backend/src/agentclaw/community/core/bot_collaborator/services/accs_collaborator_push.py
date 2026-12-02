"""协作者快照向 accs 的全量收敛推送（best-effort 边界）。

挂载点在 ``CollaboratorService.on_collaboration_changed`` —— 全部协作者
写入口的统一提交后回调；本模块只承载"推送 + 吞错 + 结构化日志"这一个
关注点（R9：collaborator_service.py 保持千行之下）。视角与
``manager_sync.notifications`` 一致：失败绝不上抛、绝不改变业务结果。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

from agentclaw.community.log import get_logger

if TYPE_CHECKING:
    from agentclaw.community.core.bot_management.services.accs_registry_service import (
        AccsBotRegistryService,
    )

logger = get_logger()


def push_collaborators_to_accs(
    accs_registry: "AccsBotRegistryService | None",
    *,
    bot_id: str,
    owner_workno: str,
    collaborators: Sequence[tuple[str, str]],
) -> None:
    """把协作者全量快照推平到 accs；未配置/未注入客户端时静默跳过。

    未登记 Bot 的 404 not_registered 由服务层视为次序窗口（非欠账）。
    accs 故障只记 ``event=accs_collaborators_sync_failed``，交由对账收敛。
    """
    if accs_registry is None:
        return
    try:
        accs_registry.sync_collaborators(
            bot_id=bot_id,
            owner_workno=owner_workno,
            collaborators=list(collaborators),
        )
    except Exception as e:  # noqa: BLE001 — best-effort 边界，见模块 docstring
        logger.error(
            "event=accs_collaborators_sync_failed bot_id=%s owner=%s error_type=%s error=%s",
            bot_id, owner_workno, type(e).__name__, e,
        )
