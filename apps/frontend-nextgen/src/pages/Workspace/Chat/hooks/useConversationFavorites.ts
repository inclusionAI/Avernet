import { supportsBotSessionFavorites } from '@/domain/botEngine';
import type { ConversationBotSection, ConversationBotView, ConversationSessionListState } from '@/domain/conversation';
import { isManagedConversationSection } from '@/domain/conversation/types';
import { conversationFavoriteService } from '@/services/workspace/conversationFavoriteService';
import { getCapabilities } from '@/capabilities';
import { useConversationStore } from '@/stores/conversationStore';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { filterRevisionOf } from './conversationSessionCache';

export interface ConversationFavoritesModel {
  toggleFavorite(botId: string, section: ConversationBotSection, sessionId: string): Promise<boolean>;
  isPending(botId: string, section: ConversationBotSection, sessionId: string): boolean;
}

const keyOf = (botId: string, section: ConversationBotSection, sessionId: string) =>
  JSON.stringify([section, botId, sessionId]);

function currentList(
  botId: string,
  section: ConversationBotSection,
  allowSharedOrigins = false,
): ConversationSessionListState | undefined {
  const store = useConversationStore.getState();
  if (section === 'friend') return store.friendBotSessionsByBotId[botId];
  const origin = store.originByManagedBotId[botId] ?? 'mine';
  const cache = store.sessionsByBotId[botId];
  // Ordinary other-user views remain read-only and intentionally have no favorite state.
  // AgentCoding is the only shared-origin exception: its mine/others/collab lists all call
  // the CodingBot favorite action and patch the currently displayed origin cache.
  if (!allowSharedOrigins && origin !== 'mine') return undefined;
  if (!cache || cache.origin !== origin) return undefined;
  if (cache.scope !== (store.effectiveScopeByManagedBotId[botId] ?? 'all')) return undefined;
  return cache.sessions;
}

function favoriteListLoading(botId: string, section: ConversationBotSection, allowSharedOrigins = false): boolean {
  const store = useConversationStore.getState();
  // 好友 Bot 的 favorite 列表分页同样阻止收藏写入(移行使 offset 前移,与分页重取互斥)。
  if (section === 'friend') {
    return (
      (store.scopeByFriendBotId[botId] ?? 'all') === 'favorite' &&
      store.friendBotSessionsByBotId[botId]?.isLoadingMore === true
    );
  }
  const origin = store.originByManagedBotId[botId] ?? 'mine';
  const cache = store.sessionsByBotId[botId];
  return (
    isManagedConversationSection(section) &&
    (allowSharedOrigins || origin === 'mine') &&
    cache?.origin === origin &&
    cache.scope === 'favorite' &&
    cache.sessions.isLoadingMore
  );
}

/** 收藏请求独立于列表加载；只回写当前用户、当前可写视图的最新缓存。 */
export function useConversationFavorites(options: {
  userId: string | null;
  managedBots: ConversationBotView[];
  friendBots: ConversationBotView[];
}): ConversationFavoritesModel {
  const { userId, managedBots, friendBots } = options;
  const contextRef = useRef(options);
  contextRef.current = options;
  const generation = useRef(0);
  const requests = useRef(new Map<string, symbol>());
  const [pending, setPending] = useState<Record<string, true>>({});
  useEffect(() => {
    generation.current += 1;
    requests.current.clear();
    setPending({});
    return () => {
      generation.current += 1;
    };
  }, [userId]);

  const toggleFavorite = useCallback(
    async (botId: string, section: ConversationBotSection, sessionId: string) => {
      const view = (isManagedConversationSection(section) ? managedBots : friendBots).find(
        (item) => item.bot.botId === botId,
      );
      const allowSharedOrigins = view?.bot.isAgentCodingBot === true;
      const current = currentList(botId, section, allowSharedOrigins)?.items.find(
        (item) => item.sessionId === sessionId,
      );
      const key = keyOf(botId, section, sessionId);
      if (
        !userId ||
        !view?.bot.chatable ||
        !supportsBotSessionFavorites(view.bot.engine) ||
        current?.favorite === undefined ||
        requests.current.has(key) ||
        favoriteListLoading(botId, section, allowSharedOrigins)
      )
        return false;
      // 与列表共用实例范围；Coding Bot 继续使用宿主收藏协议。
      const instanceScope = !view.bot.isAgentCodingBot
        ? getCapabilities().getConversationInstanceScope().value : null;
      const selectedRange = instanceScope?.getSessionRange(view.bot);
      const range = selectedRange ? { ...selectedRange } : undefined;
      const revision = filterRevisionOf(botId, useConversationStore.getState());
      const isRangeCurrent = () => {
        const latest = instanceScope?.getSessionRange(view.bot);
        return latest?.deviceUuid === range?.deviceUuid && latest?.stage === range?.stage &&
          (!range || filterRevisionOf(botId, useConversationStore.getState()) === revision);
      };
      const request = Symbol(key);
      const started = generation.current;
      const isCurrent = () => generation.current === started && contextRef.current.userId === userId;
      requests.current.set(key, request);
      setPending((state) => ({ ...state, [key]: true }));
      try {
        let favoriteState = !current.favorite;
        const codingHost = view.bot.isAgentCodingBot
          ? getCapabilities().getCodingBotConversationHost().value
          : null;

        if (view.bot.isAgentCodingBot && codingHost?.runSessionAction) {
          conversationFavoriteService.invalidate(view.bot, userId);
          const result = await codingHost.runSessionAction({
            botId: view.bot.realBotId,
            userId,
            ownerId: view.bot.ownerId,
            action: { type: 'favorite', sessionId, favorite: favoriteState },
          }).finally(() => conversationFavoriteService.invalidate(view.bot, userId));
          if (!isCurrent()) return false;
          if (!result.ok) {
            toast.error(result.message);
            return false;
          }
          favoriteState = result.favorite ?? favoriteState;
        } else {
          const result = await conversationFavoriteService.toggle(
            view.bot,
            userId,
            sessionId,
            favoriteState,
            ...(range ? [range] as const : []),
          );
          if (!isCurrent() || !isRangeCurrent()) return false;
          if (!result.ok) {
            toast.error(result.error.friendlyMessage);
            return false;
          }
          favoriteState = result.data;
        }

        const store = useConversationStore.getState();
        const list = currentList(botId, section, allowSharedOrigins);
        if (!list?.items.some((item) => item.sessionId === sessionId)) return true;
        const cache = store.sessionsByBotId[botId];
        // favorite 视图取消收藏移除行并回算 total(管理/好友同语义);all 视图仅翻转星标。
        const favoriteScope = isManagedConversationSection(section)
          ? cache?.scope === 'favorite'
          : (store.scopeByFriendBotId[botId] ?? 'all') === 'favorite';
        const remove = favoriteScope && !favoriteState;
        const next = {
          ...list,
          items: remove
            ? list.items.filter((item) => item.sessionId !== sessionId)
            : list.items.map((item) => (item.sessionId === sessionId ? { ...item, favorite: favoriteState } : item)),
          total: remove ? Math.max(0, list.total - 1) : list.total,
        };
        if (isManagedConversationSection(section)) store.setManagedBotCache(botId, { ...cache, sessions: next });
        else store.setFriendBotSessions(botId, next);
        if (
          remove &&
          store.selectedSection === section &&
          store.selectedBotId === botId &&
          store.selectedSessionId === sessionId
        ) {
          store.selectConversation({
            botId,
            section,
            origin: 'mine',
            // 好友 Bot 的主选中范围恒 all(好友筛选只作用于侧栏列表);managed 保持 favorite 视图语义。
            scope: isManagedConversationSection(section) ? 'favorite' : 'all',
            friendUserId: null,
            sessionId: null,
          });
        }
        return true;
      } catch {
        if (isCurrent()) toast.error('更新会话收藏失败，请稍后重试。');
        return false;
      } finally {
        if (isCurrent() && requests.current.get(key) === request) {
          requests.current.delete(key);
          setPending((state) => {
            const next = { ...state };
            delete next[key];
            return next;
          });
        }
      }
    },
    [userId, managedBots, friendBots],
  );

  return {
    toggleFavorite,
    isPending: (botId, section, sessionId) => {
      const view = (isManagedConversationSection(section) ? managedBots : friendBots).find(
        (item) => item.bot.botId === botId,
      );
      return (
        Boolean(pending[keyOf(botId, section, sessionId)]) ||
        favoriteListLoading(botId, section, view?.bot.isAgentCodingBot === true)
      );
    },
  };
}
