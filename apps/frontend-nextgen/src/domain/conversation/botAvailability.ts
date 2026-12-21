// Bot 可会话可用性的纯判定（原 pages/Workspace/Chat/components/ConversationBotUnavailableTooltip 内联逻辑下沉）。
// shell 层（全局搜索）与对话页目录共用同一状态词表，避免两处口径漂移；本文件只含纯逻辑，不碰 I/O。
import type { ConversationBotSection } from './types';

/** Bot 生命周期中不能进入对话的状态，及其用户可读的不可用原因。 */
export const BOT_UNAVAILABLE_REASONS: Record<string, string> = {
  FAILED: '该 Bot 因创建或运行异常暂时无法使用；可在 Bot 管理中尝试运维恢复',
  PENDING: '该 Bot 正在创建或重启中，暂时无法使用，完成后可刷新重试',
  OFFLINE: '该 Bot 已下线，暂时无法发起会话',
  RECYCLED: '该 Bot 已回收，暂时无法发起会话',
  RELEASED: '该 Bot 已回收，暂时无法发起会话',
};

/** 详情解析失败(metadata 查询异常或未知 Bot)的通用原因;合并覆盖两类失败来源,不区分细分场景。 */
export const BOT_UNAVAILABLE_DETAIL_REASON =
  '该 Bot 详情暂时无法获取，可能已下线或被删除，可刷新重试';

/** resolveBotUnavailable 只依赖的结构面；ChatBotView 等视图天然满足，避免 domain 反向依赖 services。 */
export interface ConversationAvailabilityBot {
  status?: string;
  botType?: string;
  onlineAvailable?: boolean | null;
  /** metadata 详情解析结果;仅失败兜底视图显式置 false,缺省(undefined)视为已解析。 */
  detailsResolved?: boolean;
}

/** 好友服务 Bot 无 online 发布时优先提示;详情解析失败次之;其他情况按 Bot 生命周期判定（缺省状态视为可用）。 */
export function resolveBotUnavailable(
  bot: ConversationAvailabilityBot,
  section: ConversationBotSection,
): { reason: string | null; unavailable: boolean } {
  const reason =
    section === 'friend' && bot.botType === 'service' && bot.onlineAvailable === false
      ? '该服务 Bot 尚未处于正式运行状态'
      : bot.detailsResolved === false
        ? BOT_UNAVAILABLE_DETAIL_REASON
        : bot.status
          ? BOT_UNAVAILABLE_REASONS[bot.status.toUpperCase()] ?? null
          : null;
  return { reason, unavailable: reason !== null };
}
