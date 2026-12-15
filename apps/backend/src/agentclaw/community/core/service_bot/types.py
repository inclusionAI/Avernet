"""Service Bot types and constants.

共享的类型定义和常量。
"""
from collections.abc import Iterable
from enum import Enum

from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishStatus,
)


def retreat_stage_for_status(status_value: str) -> str:
    """发布单退回草稿时,所在轨道对应的 stage 键(verify/online)。

    ONLINE_PUB/SUCCESS → online(正式运行轨);其余(BUILT/VALIDATING 等
    试运行轨,含失败前状态)→ verify。用于退回草稿时只清
    ``ext["publish"]``/``ext["restart"]`` 中该 stage 的引用 —— 否则下次
    推进到预发,BUILDING/BUILT 窗口期 get_publish_progress 按
    progress_stage_order 探测到上一轮 BaaS 发布 id,查到脏的发布进度;
    另一 stage 的数据不动。
    """
    if status_value in (PublishStatus.ONLINE_PUB.value, PublishStatus.SUCCESS.value):
        return PublishStage.ONLINE.value
    return PublishStage.VERIFY.value


def can_upgrade_publication_from_records(
    record: BotPublishRecord,
    all_records: Iterable[BotPublishRecord],
) -> bool:
    """Return the legacy Vn -> Vn+1 eligibility from an in-memory record set."""
    if record.status != PublishStatus.SUCCESS.value:
        return False
    successors = [item for item in all_records if item.last_pub_id == record.id]
    return not successors or all(
        item.status == PublishStatus.FAILED.value for item in successors
    )


def can_reset_to_draft_from_records(
    record: BotPublishRecord,
    all_records: Iterable[BotPublishRecord],
) -> tuple[bool, str]:
    """Return failed -> draft eligibility with the version-freshness guard.

    Wide-criterion guard (OpenSpec add-reset-draft-newer-version-guard,
    design D1): only the ``max(version, id)`` record of the same publication
    chain may fall back to draft. Any newer record — whatever its status —
    means the version chain has moved on and the older failed row is
    historical: flipping it back would create a zombie draft that the
    max-based action resolution silently ignores. The criterion mirrors
    ``_resolve_action_record`` / ``_project.live_version`` so the reset action
    and the "current record" semantics can never drift.
    """
    if record.status != PublishStatus.FAILED.value:
        return (
            False,
            f"只有 failed 状态的发布单可以退回草稿，当前状态: {record.status}",
        )
    latest = max(
        all_records,
        key=lambda item: ((item.version or 0), (item.id or 0)),
        default=None,
    )
    if latest is None:
        return False, f"版本记录缺失: publish_id={record.id}"
    if latest.id != record.id:
        return False, f"已有更新的版本 v{latest.version}，不能退回草稿"
    return True, ""


class PublishStage(str, Enum):
    """发布推进阶段."""
    DRAFT = "draft"    # 初稿阶段
    VERIFY = "verify"    # 验证阶段
    EVAL = "eval"      # 评估阶段
    ONLINE = "online"    # 发布上线阶段


class OnlineDeployDecision(str, Enum):
    """How an online deploy should treat the record's current/previous bot.

    Chosen by ``_decide_online_deploy`` from the candidate bot's live BaaS status
    and the bot's container provider, and used identically by every online deploy
    seam (release, retry, re-publish, restart).
    """
    # Reuse the existing bot in place (BaaS UPDATE / upgrade) — no new bot.
    UPGRADE = "upgrade"
    # The existing bot cannot be reused (e.g. a teclaw container the UPDATE cannot
    # rebuild): retire it, then create a fresh bot — so nothing is orphaned.
    RETIRE_THEN_FIRST_RELEASE = "retire_then_first_release"
    # No reusable bot exists (already gone / none bound): just create a new one.
    FIRST_RELEASE = "first_release"


def is_editable_bot(bot_type: str, stage: str) -> bool:
    """Bot 容器内配置是否可编辑。

    唯一规则:只有 service 发布到 online 才锁死(线上不可编辑);
    personal 任何态、service 草稿都可改。set_read_only / can_edit_bot 共用此判定。
    """
    # 服务 bot 仅草稿可编辑;verify/online 都是打包发布的运行态,只读。
    return bot_type != "service" or stage == PublishStage.DRAFT.value
