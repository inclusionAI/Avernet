import { getCapabilities } from '@/capabilities';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { splitBotId } from '@/services/workspace/botSessionService';
import { collaborationCandidateService } from '@/services/workspace/collaborationCandidateService';
import { useCallback, useEffect, useState } from 'react';
import { useFriendBotSectionSync } from './useFriendBotSectionSync';

export interface UseFriendBotsResult {
  friendBots: ChatBotView[];
  isLoading: boolean;
  error: string | null;
  reload: () => void;
}

function toChatBotView(bot: {
  id: string;
  name: string;
  online: boolean;
  reachability?: string;
  engine?: string;
  botType?: string;
  templateType?: string;
  templateName?: string;
  detailsResolved?: boolean;
  /** Bot 实例运行状态(ACTIVE/PENDING/FAILED);2026-10-21 起从 metadata 详情透传,缺省视为可用。 */
  botStatus?: string;
  /** 服务 Bot online 发布可用性;对话菜单与对话页目录统一按此折叠 chatable(2026-12-21 对齐)。 */
  onlineAvailable?: boolean | null;
}): ChatBotView {
  const { realBotId, ownerId } = splitBotId(bot.id);
  return {
    botId: bot.id,
    realBotId,
    ownerId,
    displayName: bot.name,
    online: bot.online,
    reachability: bot.reachability === 'unreachable' ? 'unreachable' : 'reachable',
    // chatable 口径与 conversationService.toConversationFriendBotView 对齐:详情解析失败
    // 或好友服务 Bot 无 online 发布均不可发起会话。
    chatable: bot.detailsResolved !== false && !(bot.botType === 'service' && bot.onlineAvailable === false),
    engine: bot.engine,
    botType: bot.botType,
    templateType: bot.templateType,
    templateName: bot.templateName,
    isFriendBot: true,
    status: bot.botStatus,
    onlineAvailable: bot.onlineAvailable,
    detailsResolved: bot.detailsResolved,
  };
}

/**
 * useFriendBots —— 通过 Friend Connections + metadata/queries 两步拉取当前身份的好友 Bot 列表，
 * 映射为 ChatBotView 与 mine Bot 统一消费。
 */
export function useFriendBots(
  activeIdentityId: string | null,
  isUserIdentity: boolean,
  enabled: boolean = true,
): UseFriendBotsResult {
  const [friendBots, setFriendBots] = useState<ChatBotView[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  useEffect(() => {
    if (!enabled) {
      setFriendBots([]);
      setError(null);
      return;
    }
    let actorId = activeIdentityId;
    if (isUserIdentity) {
      const currentUserId = getCapabilities().getCurrentOpenApiUserId({
        activeIdentityId: activeIdentityId ?? undefined,
      });
      if (currentUserId.status === 'available' && currentUserId.value) actorId = currentUserId.value;
    }
    if (!actorId || actorId === 'me') {
      setFriendBots([]);
      setError(null);
      return;
    }
    let cancelled = false;
    setIsLoading(true);
    setError(null);
    collaborationCandidateService
      .listFriends(actorId, {
        actorType: isUserIdentity ? 'human' : 'bot',
        offset: 0,
        limit: 100,
      })
      .then((res) => {
        if (cancelled) return;
        if (res.ok) setFriendBots(res.data.items.map(toChatBotView));
        else {
          setFriendBots([]);
          setError(res.error.friendlyMessage);
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeIdentityId, isUserIdentity, enabled, reloadNonce]);

  const reload = useCallback(() => setReloadNonce((current) => current + 1), []);

  // 列表就绪后纠正已展开好友 bot 的分区归属（冷启动深链缺省记 'mine' 会让好友行折叠、列表不可见）。
  useFriendBotSectionSync(friendBots);

  return { friendBots, isLoading, error, reload };
}
