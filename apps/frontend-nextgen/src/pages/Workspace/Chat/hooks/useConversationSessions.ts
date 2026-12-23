// 会话列表 Hook:管理/团队 Bot 的 mine/others 来源窗口，以及好友 Bot 会话。
// 来源由后端筛选；列表首拉/游标续查与写操作互斥。
// 缓存态拼装/写复用 ./conversationSessionCache;分页请求生命周期(代次/去重/写回校验)
// 拆至 ./conversationSessionPageRequest(文件大小阈值,行为不变)。
import { getCapabilities } from '@/capabilities';
import { usesLocalCodingSessionSearch } from '@/domain/conversation/codingSessionSearch';
import { extractCodingSessionCreatorUserId } from '@/domain/conversation/codingSessionOwnership';
import type {
  ConversationBotSection,
  ConversationBotView,
  ConversationOrigin,
  ConversationSessionScope,
} from '@/domain/conversation/types';
import { isManagedConversationSection } from '@/domain/conversation/types';
import { useConversationStore } from '@/stores/conversationStore';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import {
  createSessionRequestContext,
  loadSessionPage,
  type ConversationSessionRequestContext,
} from './conversationSessionPageRequest';
import { useConversationBotExpansion } from './useConversationBotExpansion';
import { useConversationFavorites } from './useConversationFavorites';
import { useConversationSessionArchives } from './useConversationSessionArchives';
import { useConversationFavoriteScope } from './useConversationFavoriteScope';
import { useConversationSessionActions } from './useConversationSessionActions';
import { useConversationSessionCreation } from './useConversationSessionCreation';
import type { ConversationSessionsModel } from './useConversationSessions.types';

export type { ConversationSessionsModel } from './useConversationSessions.types';

export function useConversationSessions(options: {
  userId: string | null;
  managedBots: ConversationBotView[];
  friendBots: ConversationBotView[];
}): ConversationSessionsModel {
  const { userId, managedBots, friendBots } = options;
  useConversationFavoriteScope(managedBots, friendBots);
  const favorites = useConversationFavorites(options);
  const actions = useConversationSessionActions(options);
  const expandedBotIds = useConversationStore((s) => s.expandedBotIds);
  const originByManagedBotId = useConversationStore((s) => s.originByManagedBotId);
  const effectiveScopeByManagedBotId = useConversationStore((s) => s.effectiveScopeByManagedBotId);
  const scopeByFriendBotId = useConversationStore((s) => s.scopeByFriendBotId);
  const sessionKeyByBotId = useConversationStore((s) => s.sessionKeyByBotId);
  const sessionFilterRevisionByBotId = useConversationStore((s) => s.sessionFilterRevisionByBotId);
  // 同一 Bot 可同时出现在「我协作的 Bot」(section=team)与「好友 Bot」(section=friend):
  // 两套关系数据独立,展示入口也必须各自可展开。这里按 (section,botId) 精确定位,
  // 避免旧的 botId 单键映射让后写入的好友视图覆盖团队视图,导致团队行无法展开/选中。
  const viewsByBotId = useMemo(() => {
    const map = new Map<string, ConversationBotView[]>();
    for (const view of [...managedBots, ...friendBots]) {
      const views = map.get(view.bot.botId);
      if (views) views.push(view);
      else map.set(view.bot.botId, [view]);
    }
    return map;
  }, [managedBots, friendBots]);
  const viewBySectionKey = useMemo(() => {
    const map = new Map<string, ConversationBotView>();
    for (const view of [...managedBots, ...friendBots]) map.set(`${view.section}:${view.bot.botId}`, view);
    return map;
  }, [managedBots, friendBots]);
  const findView = useCallback(
    (botId: string, section?: ConversationBotSection): ConversationBotView | undefined => {
      if (section) return viewBySectionKey.get(`${section}:${botId}`);
      const views = viewsByBotId.get(botId);
      return views?.find((view) => isManagedConversationSection(view.section)) ?? views?.[0];
    },
    [viewBySectionKey, viewsByBotId],
  );
  const expandBot = useConversationBotExpansion(userId);
  const sessionCreation = useConversationSessionCreation(userId, findView);
  const focusRestoredSession = useCallback(
    ({ view, origin, sessionId }: { view: ConversationBotView; origin: ConversationOrigin; sessionId: string }) => {
      const botId = view.bot.botId;
      const storeNow = useConversationStore.getState();
      storeNow.setCodingSessionKeyFilter(botId, '');
      storeNow.setManagedBotScope(botId, 'all');
      storeNow.selectConversation({
        botId,
        section: view.section,
        origin,
        scope: 'all',
        friendUserId: null,
        sessionId,
      });
    },
    [],
  );
  const archives = useConversationSessionArchives({ userId, managedBots, onRestoredSessionFocus: focusRestoredSession });
  // 请求上下文(代次/在途去重)挂载一份;分页请求主体拆见 ./conversationSessionPageRequest。
  const requestCtxRef = useRef<ConversationSessionRequestContext | null>(null);
  if (!requestCtxRef.current) requestCtxRef.current = createSessionRequestContext(userId);
  const requestCtx = requestCtxRef.current;
  requestCtx.userId.current = userId;
  useEffect(() => {
    requestCtx.generation.current += 1; // 用户切换:在途旧响应整体作废。
    requestCtx.inFlight.clear();
  }, [requestCtx, userId]);
  useEffect(
    () => () => {
      requestCtx.generation.current += 1;
    },
    [requestCtx],
  );
  const loadPage = useRef((view: ConversationBotView, more: boolean, perfOp?: string | null): void =>
    loadSessionPage(requestCtx, actions.isPending, view, more, perfOp),
  ).current;
  const ensureViewLoaded = useRef((view: ConversationBotView, perfOp?: string | null): void => {
    if (isManagedConversationSection(view.section) &&
        (useConversationStore.getState().effectiveScopeByManagedBotId[view.bot.botId] ?? 'all') === 'archived') {
      // 已归档范围不载入；携带 op 时就地按取消收口（loadSessionPage 不触达）。
      if (perfOp) getCapabilities().perfTelemetry.actionEnd(perfOp, 'cancelled');
      return;
    }
    // mine/others 均消费后端来源窗口；不再按好友目录逐组拉取。
    loadPage(view, false, perfOp);
  }).current;
  const scopeSignature = useMemo(
    () =>
      Object.keys({
        // Keep membership stable when a local key is first submitted or cleared.
        ...Object.fromEntries(viewsByBotId),
        ...originByManagedBotId,
        ...effectiveScopeByManagedBotId,
        ...scopeByFriendBotId,
        ...sessionKeyByBotId,
        ...sessionFilterRevisionByBotId,
      })
        .sort()
        .map((botId) => {
          const view = findView(botId);
          const scope = effectiveScopeByManagedBotId[botId] ?? 'all';
          const requestSessionKey = view && usesLocalCodingSessionSearch(view, scope)
            ? ''
            : sessionKeyByBotId[botId] ?? '';
          return `${botId}:${originByManagedBotId[botId] ?? 'mine'}:${scope}:${
            scopeByFriendBotId[botId] ?? 'all'
          }:${requestSessionKey}:${sessionFilterRevisionByBotId[botId] ?? 0}`;
        })
        .join('|'),
    [
      findView,
      viewsByBotId,
      effectiveScopeByManagedBotId,
      originByManagedBotId,
      scopeByFriendBotId,
      sessionFilterRevisionByBotId,
      sessionKeyByBotId,
    ],
  );
  const pendingActions = [...managedBots, ...friendBots]
    .map((view) => (actions.isPending(view.bot.botId, view.section) ? view.bot.botId : ''))
    .join('|');
  const prevExpandedRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!userId) return;
    const prev = prevExpandedRef.current;
    prevExpandedRef.current = new Set(Object.keys(expandedBotIds));
    const perf = getCapabilities().perfTelemetry;
    for (const botId of Object.keys(expandedBotIds)) {
      const views = viewsByBotId.get(botId);
      if (!views?.length) continue;
      // 展开打点只挂"未展开 → 展开"transition(真实用户交互语义;coding/不可聊 Bot 不计),
      // 终态由 loadSessionPage 回报(去重/缓存命中=success,请求成败/漂移口径见该模块)。
      // toggleBot 的同步首拉先落 in-flight,本 effect 随后的 ensure 会走去重命中即收口,
      // 与旧 loadFirstPage 接线口径一致;scopeSignature/pendingActions 触发的补刷不带 op。
      // 双关系 Bot 的 friend/team 两个入口共享 botId 展开态,两个视图都要按各自 section
      // 拉取会话;打点只消费一次,避免一条 Bot 重复起 operation。
      let perfOp = !prev.has(botId) && views.some((view) => view.bot.chatable && !view.bot.isAgentCodingBot)
        ? perf.actionStart('expand_session_list', { dims: { bot_id: botId } })
        : null;
      for (const view of views) {
        const useOp = perfOp && view.bot.chatable && !view.bot.isAgentCodingBot ? perfOp : null;
        ensureViewLoaded(view, useOp);
        if (useOp) perfOp = null;
      }
    }
  }, [viewsByBotId, ensureViewLoaded, expandedBotIds, scopeSignature, userId, pendingActions]);
  const toggleBot = useCallback(
    (botId: string, section: ConversationBotSection): void => {
      const view = findView(botId, section);
      if (!view) return;
      const store = useConversationStore.getState();
      if (store.expandedBotIds[botId]) store.setExpandedBot(botId, false);
      else {
        // Browsing a different Bot cannot operate an archive panel owned by a detached runtime.
        if (view.bot.isAgentCodingBot && isManagedConversationSection(section) &&
            (store.selectedBotId !== botId || store.selectedSection !== section) &&
            store.effectiveScopeByManagedBotId[botId] === 'archived') {
          store.setCodingSessionKeyFilter(botId, '');
          store.setManagedBotScope(botId, 'all');
        }
        expandBot(view);
        ensureViewLoaded(view);
      }
    },
    [findView, ensureViewLoaded, expandBot],
  );
  const selectSession = useCallback(
    (section: ConversationBotSection, botId: string, sessionId: string): void => {
      const store = useConversationStore.getState();
      if (!store.expandedBotIds[botId]) store.setExpandedBot(botId, true);
      const scope = isManagedConversationSection(section) ? store.effectiveScopeByManagedBotId[botId] ?? 'all' : 'all';
      const view = findView(botId, section);
      const origin =
        isManagedConversationSection(section)
          ? store.originByManagedBotId[botId] ?? 'mine'
          : 'mine';
      // 行来源于当前列表缓存;写选中前保留会话快照,过滤重建列表后主会话仍可解析。
      const managedCache = isManagedConversationSection(section) ? store.sessionsByBotId[botId] : undefined;
      const session = isManagedConversationSection(section)
        ? managedCache?.origin === origin && managedCache?.scope === scope
          ? managedCache.sessions.items.find((item) => item.sessionId === sessionId)
          : undefined
        : store.friendBotSessionsByBotId[botId]?.items.find((item) => item.sessionId === sessionId);
      const friendUserId =
        origin === 'others' && view?.bot.isAgentCodingBot ? extractCodingSessionCreatorUserId(sessionId) : null;
      if (session) {
        store.setSelectedSessionSnapshot({
          section,
          botId,
          origin,
          scope,
          friendUserId,
          session,
          friend: null,
        });
      }
      store.selectConversation({
        botId,
        section,
        origin,
        scope,
        friendUserId,
        sessionId,
      });
    },
    [findView],
  );
  const loadMoreSessions = useCallback(
    async (botId: string, section: ConversationBotSection, scope: ConversationSessionScope): Promise<void> => {
      const view = findView(botId, section);
      if (!view) return;
      // friend 范围由 Store 快照在 loadPage 内读取,入参 scope 仅用于 managed 缓存一致性校验。
      if (isManagedConversationSection(section)) {
        const store = useConversationStore.getState();
        if (scope === 'archived') return;
        const cached = store.sessionsByBotId[botId];
        const origin = store.originByManagedBotId[botId] ?? 'mine';
        if (!cached || cached.origin !== origin || cached.scope !== scope) return;
      }
      loadPage(view, true);
    },
    [findView, loadPage],
  );
  const retrySessions = useCallback(
    (botId: string, section: ConversationBotSection) => {
      const view = findView(botId, section);
      if (!view) return;
      expandBot(view);
      ensureViewLoaded(view);
    },
    [findView, ensureViewLoaded, expandBot],
  );
  return {
    actions,
    favorites,
    archives,
    openBotIds: expandedBotIds,
    toggleBot,
    selectMineSession: (botId, sessionId, section) =>
      selectSession(section ?? findView(botId)?.section ?? 'managed', botId, sessionId),
    selectFriendBotSession: (botId, sessionId) => selectSession('friend', botId, sessionId),
    createSession: sessionCreation.createSession,
    isCreatingSession: sessionCreation.isCreatingSession,
    creationErrorFor: sessionCreation.creationErrorFor,
    retrySessions,
    loadMoreSessions,
  };
}
