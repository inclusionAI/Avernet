import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import { botSessionService } from '@/services/workspace/botSessionService';
import type { DomainError } from '@/services/workspace/identityService';
import { getCapabilities } from '@/capabilities';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { useCallback, useEffect, useMemo } from 'react';
import { toast } from 'sonner';
import { useBotSessionMap } from './useBotSessionMap';
import type { UseBotSessionsResult } from './useBotSessions.types';
import { useBotSessionTitleActions } from './useBotSessionTitleActions';
import { useDirectSessionFallback } from './useDirectSessionFallback';
const notifyError = (err: DomainError): void => {
  toast.error(err.friendlyMessage);
};
const errOf = (res: { ok: false; error: DomainError }): DomainError => res.error;
export type { UseBotSessionsResult } from './useBotSessions.types';
/** useBotSessions 编排 bot 单聊会话列表:展开懒加载、选中、新建/删除(镜像 useGroupSessions)。 */
export function useBotSessions(
  chatBots: ChatBotView[],
  expandedBotIds: string[],
  activeIdentityId: string | null,
  isBotListsLoading = false,
): UseBotSessionsResult {
  const selectedBotSessionId = useWorkspaceStore((s) => s.selectedBotSessionId);
  const selectBotSession = useWorkspaceStore((s) => s.selectBotSession);
  const {
    rawByBotId,
    favoriteByBotId,
    pageMetaByBotId,
    favoritePageMetaByBotId,
    isLoading,
    updateBotSessions,
    updateBotFavoriteSessions,
    reloadBot,
    loadFavoriteSessions: loadFavoriteSessionsFromMap,
    loadMoreSessions: loadMoreSessionsFromMap,
    toggleBotExpanded: toggleBotExpandedFromMap,
    setRawByBotId,
    loadedRef,
  } = useBotSessionMap(chatBots, expandedBotIds, activeIdentityId);
  const { renameSession, renameSessionOnFirstMessage } = useBotSessionTitleActions(
    activeIdentityId,
    updateBotSessions,
    updateBotFavoriteSessions,
  );

  useDirectSessionFallback(
    activeIdentityId,
    chatBots,
    expandedBotIds,
    rawByBotId,
    setRawByBotId,
    loadedRef,
    isBotListsLoading,
  );

  const selectedBotId = expandedBotIds[0] ?? null;
  const selectedSession = useMemo(() => {
    if (!selectedBotId || !selectedBotSessionId) return null;
    return rawByBotId[selectedBotId]?.find((s) => s.sessionId === selectedBotSessionId) ?? null;
  }, [selectedBotId, rawByBotId, selectedBotSessionId]);
  const selectSession = useCallback((id: string | null) => selectBotSession(id), [selectBotSession]);

  // 与协作群一致：Bot 展开并完成会话加载后，当前无选择时自动打开首条会话。
  useEffect(() => {
    if (selectedBotSessionId) return;
    const expandedBotId = expandedBotIds[0];
    if (!expandedBotId) return;
    const first = rawByBotId[expandedBotId]?.[0];
    if (first) selectBotSession(first.sessionId);
  }, [expandedBotIds, rawByBotId, selectedBotSessionId, selectBotSession]);
  const openSession = useCallback(
    (botId: string, sessionId: string) => {
      if (!useWorkspaceStore.getState().expandedBotIds[botId]) {
        toggleBotExpandedFromMap(botId, chatBots.find((b) => b.botId === botId)?.isFriendBot ? 'friend' : 'mine');
      }
      selectBotSession(sessionId);
      useWorkspaceStore.getState().bumpHistoryRefresh();
    },
    [chatBots, toggleBotExpandedFromMap, selectBotSession],
  );
  const createSession = useCallback(
    async (bot: ChatBotView, title: string = '新会话'): Promise<BotChatSessionView | null> => {
      if (!activeIdentityId) return null;
      // 常用操作打点（语雀"操作返回时间"）：新建会话端到端；sessionKind 不喂 S2/S3
      // 键——create 接口由 fetch-hook 抽 S1 信号推 new（见 infer.ts 推断链）。
      // engine/botKind：发起即知（台账"区分不同引擎/服务非服务"切分维度）；缺 engine 不注入。
      const perf = getCapabilities().perfTelemetry;
      const perfOp = perf.actionStart('create_session', {
        dims: { entry: 'chat', bot_id: bot.botId },
        ...(bot.engine ? { engine: bot.engine } : {}),
        botKind: bot.botType === 'service' ? 'service' : 'non-service',
      });
      const res = await botSessionService.createSession(bot, activeIdentityId, title);
      if (perfOp && res.ok) {
        // 首反馈锚（台账 ≤200ms 口径"用户可以输入会话"）：会话条目前置上屏即用户
        // 可见首个反馈；选中生效/composer 渲染为同帧提交，锚差在毫秒级。
        perf.markFirstFeedback(perfOp);
      }
      if (perfOp) perf.actionEnd(perfOp, res.ok ? 'success' : 'failed', res.ok ? undefined : 'request');
      if (!res.ok) {
        notifyError(errOf(res));
        return null;
      }
      const created = res.data;
      updateBotSessions(bot.botId, (list) => [created, ...list.filter((s) => s.sessionId !== created.sessionId)]);
      selectBotSession(created.sessionId);
      toast.success('会话已创建');
      const detail = await botSessionService.getSessionDetail(bot, activeIdentityId, created.sessionId);
      if (detail.ok) {
        updateBotSessions(bot.botId, (list) =>
          list.map((session) =>
            session.sessionId === created.sessionId
              ? { ...session, ...detail.data, sessionId: created.sessionId }
              : session,
          ),
        );
        return detail.data;
      }
      return created;
    },
    [activeIdentityId, selectBotSession, updateBotSessions],
  );
  const deleteSession = useCallback(
    async (bot: ChatBotView, sessionId: string): Promise<boolean> => {
      if (!activeIdentityId) return false;
      const res = await botSessionService.deleteSession(bot, activeIdentityId, sessionId);
      if (!res.ok) {
        notifyError(errOf(res));
        return false;
      }
      updateBotSessions(bot.botId, (list) => {
        const next = list.filter((s) => s.sessionId !== sessionId);
        if (useWorkspaceStore.getState().selectedBotSessionId === sessionId) {
          selectBotSession(next[0]?.sessionId ?? null);
        }
        return next;
      });
      updateBotFavoriteSessions(bot.botId, (list) => list.filter((s) => s.sessionId !== sessionId));
      toast.success('会话已删除');
      return true;
    },
    [activeIdentityId, updateBotFavoriteSessions, updateBotSessions, selectBotSession],
  );
  const clearContext = useCallback(
    async (bot: ChatBotView, sessionId: string): Promise<boolean> => {
      if (!activeIdentityId) return false;
      const res = await botSessionService.clearContext(bot, activeIdentityId, sessionId);
      if (!res.ok) {
        notifyError(errOf(res));
        return false;
      }
      updateBotSessions(bot.botId, (list) =>
        list.map((session) => (session.sessionId === sessionId ? { ...session, messageCount: 0 } : session)),
      );
      updateBotFavoriteSessions(bot.botId, (list) =>
        list.map((session) => (session.sessionId === sessionId ? { ...session, messageCount: 0 } : session)),
      );
      if (useWorkspaceStore.getState().selectedBotSessionId === sessionId) {
        useWorkspaceStore.getState().bumpHistoryRefresh();
      }
      toast.success('会话上下文已清除');
      return true;
    },
    [activeIdentityId, updateBotFavoriteSessions, updateBotSessions],
  );

  const toggleFavorite = useCallback(
    async (botId: string, sessionId: string): Promise<boolean> => {
      if (!activeIdentityId) return false;
      const bot = chatBots.find((b) => b.botId === botId);
      if (!bot) return false;
      const current =
        favoriteByBotId[botId]?.find((session) => session.sessionId === sessionId) ??
        rawByBotId[botId]?.find((session) => session.sessionId === sessionId);
      const fav = current ? !current.favorite : true;
      const res = await botSessionService.toggleFavorite(bot, activeIdentityId, sessionId, fav);
      if (!res.ok) {
        toast.error(res.error.friendlyMessage);
        return false;
      }
      updateBotSessions(botId, (list) =>
        list.map((s) => (s.sessionId === sessionId ? { ...s, favorite: res.data } : s)),
      );
      if (favoriteByBotId[botId] !== undefined) {
        updateBotFavoriteSessions(botId, (list) => {
          if (!res.data) return list.filter((session) => session.sessionId !== sessionId);
          if (list.some((session) => session.sessionId === sessionId)) {
            return list.map((session) => (session.sessionId === sessionId ? { ...session, favorite: true } : session));
          }
          return current ? [{ ...current, favorite: true }, ...list] : list;
        });
      }
      return true;
    },
    [activeIdentityId, chatBots, favoriteByBotId, rawByBotId, updateBotFavoriteSessions, updateBotSessions],
  );
  const loadFavoriteSessions = useCallback(
    async (botId: string): Promise<void> => {
      if (!activeIdentityId) return;
      const bot = chatBots.find((b) => b.botId === botId);
      if (!bot) return;
      await loadFavoriteSessionsFromMap(bot, activeIdentityId);
    },
    [activeIdentityId, chatBots, loadFavoriteSessionsFromMap],
  );

  const loadMoreSessions = useCallback(
    (botId: string, mode: 'all' | 'favorite'): Promise<void> => {
      if (!activeIdentityId) return Promise.resolve();
      const bot = chatBots.find((b) => b.botId === botId);
      return bot ? loadMoreSessionsFromMap(bot, activeIdentityId, mode) : Promise.resolve();
    },
    [activeIdentityId, chatBots, loadMoreSessionsFromMap],
  );

  const updateSessionModel = useCallback(
    (botId: string, sessionId: string, model: string) => {
      updateBotSessions(botId, (list) =>
        list.map((session) => (session.sessionId === sessionId ? { ...session, model } : session)),
      );
    },
    [updateBotSessions],
  );

  return {
    sessionsByBotId: rawByBotId,
    favoriteSessionsByBotId: favoriteByBotId,
    sessionPageMetaByBotId: pageMetaByBotId,
    favoriteSessionPageMetaByBotId: favoritePageMetaByBotId,
    isSessionsLoading: isLoading,
    selectedBotSessionId,
    selectedSession,
    selectSession,
    openSession,
    createSession,
    deleteSession,
    renameSession,
    renameSessionOnFirstMessage,
    clearContext,
    toggleFavorite,
    loadFavoriteSessions,
    loadMoreSessions,
    updateSessionModel,
    reloadBot: (botId: string): Promise<void> => {
      const bot = chatBots.find((b) => b.botId === botId);
      if (bot && activeIdentityId) return reloadBot(bot, activeIdentityId);
      return Promise.resolve();
    },
    toggleBotExpanded: toggleBotExpandedFromMap,
  };
}
