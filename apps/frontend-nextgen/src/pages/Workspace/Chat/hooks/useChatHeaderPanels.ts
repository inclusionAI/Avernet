import { useSessionTaskPanelBootstrap } from '@/hooks/useSessionTaskPanelBootstrap';
import { useSessionTaskPanelTab } from '@/hooks/useSessionTaskPanelTab';
import { createBotTaskHistoryReader } from '@/services/tasks/panel/taskPanelHistoryAdapter';
import {
  markTaskNavigationRouteHydrated,
  shouldPreserveTaskPanelForSession,
} from '@/services/tasks/taskConversationNavigation';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSessionHistorySearchModel } from './sessionHistorySearchModel';
import { reopenSidePaneTabsFromMessages, sessionHasSidePaneContent } from './sidePaneContent';
import { useSidePanePanelMutex } from './sidePanePanelMutex';

import type {
  ChatHeaderFavoritesModel,
  ChatHeaderPanelKind,
  UseChatHeaderPanelsOptions,
  UseChatHeaderPanelsResult,
} from './useChatHeaderPanels.types';
export type {
  ChatHeaderFavoritesModel,
  ChatHeaderPanelKind,
  UseChatHeaderPanelsOptions,
  UseChatHeaderPanelsResult,
} from './useChatHeaderPanels.types';

export type { UseSessionHistorySearchModel } from './sessionHistorySearchModel';
export { reopenSidePaneTabsFromMessages, sessionHasSidePaneContent } from './sidePaneContent';

const HIGHLIGHT_TIMEOUT_MS = 3000;

export function useChatHeaderPanels(options: UseChatHeaderPanelsOptions): UseChatHeaderPanelsResult {
  const { session, messages, panelRef } = options;
  const sessionId = session?.sessionId ?? null;
  const sessionKey = JSON.stringify([options.userId, options.botId, session?.botId, sessionId]);
  const scope = useMemo(() => ({}), [sessionKey]);
  const activeScope = useRef<object | null>(scope);
  activeScope.current = scope;
  useEffect(() => {
    activeScope.current = scope;
    return () => {
      if (activeScope.current === scope) activeScope.current = null;
    };
  }, [scope]);

  const sidePaneEnabled = options.sidePaneEnabled !== false;
  const taskHistory = useMemo(
    () => (options.bot && options.userId ? createBotTaskHistoryReader(options.bot, options.userId) : null),
    [options.bot, options.userId],
  );
  const taskRecovery = useSessionTaskPanelBootstrap({
    history: taskHistory,
    kind: options.section === 'friend' ? 'friend' : 'bot',
    enabled: options.historyReady !== false,
    sessionId: sidePaneEnabled ? sessionId : null,
    botId: sidePaneEnabled ? (options.bot?.botId ?? options.session?.botId ?? options.botId) : null,
    userId: sidePaneEnabled ? options.userId : null,
    panelRef,
  });

  const taskTab = useSessionTaskPanelTab(sessionId);

  const [openPanel, setOpenPanel] = useState<ChatHeaderPanelKind | null>(null);
  // ChatLayoutPanelSlot echoes actual SDK state; toggles mirror it optimistically.
  const [sidePaneOpen, setSidePaneOpen] = useState(false);
  const [highlightMessageId, setHighlightMessageId] = useState<string | null>(null);
  const highlightTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const closeHeaderPanels = useCallback(() => {
    setOpenPanel(null);
    options.closeFileDrawer();
  }, [options.closeFileDrawer]);
  // 右缘域面板 × 副屏互斥：副屏为 AppShell 悬浮层，展开后整条盖住右缘面板让位区——委托互斥 Hook。
  const sidePaneMutex = useSidePanePanelMutex({
    panelRef,
    sidePaneOpen,
    panelsOpen: openPanel !== null || options.fileDrawerOpen,
    closePanels: closeHeaderPanels,
    onMirrorChange: setSidePaneOpen,
  });

  const runAfterEscortClose = useCallback(
    (proceed: () => void) => {
      if (activeScope.current !== scope) return;
      const guarded = () => {
        if (activeScope.current === scope) proceed();
      };
      if (openPanel === 'escort' && options.beforeEscortClose) options.beforeEscortClose(guarded);
      else guarded();
    },
    [openPanel, options.beforeEscortClose, scope],
  );
  const changePanel = useCallback(
    (kind: ChatHeaderPanelKind, toggle: boolean) => {
      if (!toggle && openPanel === kind) return;
      runAfterEscortClose(() => {
        setOpenPanel((current) => {
          if (!toggle && current === kind) return current;
          const next = toggle && current === kind ? null : kind;
          if (next !== null) {
            options.closeFileDrawer();
            sidePaneMutex.dismissSidePaneForPanels();
            if (next === 'escort') setSidePaneOpen(false);
          }
          return next;
        });
      });
    },
    [openPanel, options.closeFileDrawer, sidePaneMutex, runAfterEscortClose],
  );
  const togglePanel = useCallback((kind: ChatHeaderPanelKind) => changePanel(kind, true), [changePanel]);
  const showPanel = useCallback((kind: ChatHeaderPanelKind) => changePanel(kind, false), [changePanel]);
  const closePanel = useCallback(() => runAfterEscortClose(() => setOpenPanel(null)), [runAfterEscortClose]);
  const onSidePaneIsOpenChange = useCallback(
    (open: boolean) => {
      if (activeScope.current !== scope) return;
      if (!open || openPanel !== 'escort') {
        sidePaneMutex.onSidePaneIsOpenChange(open);
        return;
      }
      let synchronous = true;
      let committed = false;
      runAfterEscortClose(() => {
        committed = true;
        sidePaneMutex.onSidePaneIsOpenChange(true);
        if (!synchronous) panelRef.current?.openPanel();
      });
      synchronous = false;
      // An automatic SDK open must yield while discard/cancel is pending, not erase the draft.
      if (!committed) panelRef.current?.closePanel();
    },
    [openPanel, panelRef, runAfterEscortClose, sidePaneMutex, scope],
  );
  const resetAll = useCallback(() => {
    setOpenPanel(null);
    options.closeFileDrawer();
  }, [options]);

  const lastSessionKeyRef = useRef(sessionKey);
  const [sessionEpoch, setSessionEpoch] = useState(0);
  if (lastSessionKeyRef.current !== sessionKey) {
    lastSessionKeyRef.current = sessionKey;
    setOpenPanel(null);
    setHighlightMessageId(null);
    // useBotChat closes/clears SDK tabs at this boundary; retain only explicit task navigation.
    if (!shouldPreserveTaskPanelForSession(sessionId, '/workspace/chat')) setSidePaneOpen(false);
    // 让位回开标记同边界作废：副屏已 closePanelForce 清 tabs，回开会被 autoCloseWhenEmpty 空弹。
    sidePaneMutex.clearSidePaneExclusion();
    setSessionEpoch((epoch) => epoch + 1);
  }
  useEffect(() => {
    markTaskNavigationRouteHydrated(sessionId, '/workspace/chat');
  }, [sessionId]);

  // 副屏判空：无内容也不可重建 Task tab 时才禁用 Monitor；已打开的 TaskPanel 必须保持可切。
  const sidePaneDisabled = useMemo(
    () =>
      !sidePaneEnabled ||
      (!sidePaneOpen &&
        !sessionHasSidePaneContent(messages) &&
        !taskTab &&
        !['incomplete', 'error'].includes(taskRecovery.status)),
    [messages, sidePaneEnabled, sidePaneOpen, taskTab, taskRecovery.status],
  );

  const toggleSidePane = useCallback(() => {
    if (!sidePaneEnabled) return;
    if (['incomplete', 'error'].includes(taskRecovery.status)) {
      void taskRecovery.continueRecovery();
      return;
    }
    setSidePaneOpen((current) => {
      const next = !current;
      const panel = panelRef.current;
      if (!panel) return current; // 面板容器未挂载（只读态/舞台切换中）：不翻镜像。
      if (!next) {
        panel.closePanel();
        return false;
      }
      // Rebuild tabs idempotently; bare openPanel would auto-close an empty SDK panel.
      return reopenSidePaneTabsFromMessages(messages, panel, taskTab);
    });
  }, [panelRef, messages, sidePaneEnabled, taskTab, taskRecovery.status, taskRecovery.continueRecovery]);

  const favorites = useMemo<ChatHeaderFavoritesModel>(() => {
    const favorite = session?.favorite === true;
    const pending =
      session && options.botId ? options.favoritePending(options.botId, options.section, session.sessionId) : false;
    return {
      favorite,
      disabled: !session || session.favorite === undefined || !options.botId || pending,
      onToggle: () => {
        if (!session || !options.botId) return;
        void options.toggleFavorite(options.botId, options.section, session.sessionId);
      },
    };
  }, [session, options]);

  const historySearch = useSessionHistorySearchModel(messages, sessionEpoch);

  const locateMessage = useCallback((messageId: string) => {
    setOpenPanel(null);
    setHighlightMessageId(messageId);
    if (highlightTimer.current) clearTimeout(highlightTimer.current);
    highlightTimer.current = setTimeout(() => setHighlightMessageId(null), HIGHLIGHT_TIMEOUT_MS);
  }, []);

  return {
    openPanel,
    togglePanel,
    showPanel,
    closePanel,
    runAfterEscortClose,
    dismissSidePaneForPanels: sidePaneMutex.dismissSidePaneForPanels,
    resetAll,
    favorites,
    sidePaneOpen,
    sidePaneDisabled,
    toggleSidePane,
    onSidePaneIsOpenChange,
    historySearch,
    highlightMessageId,
    locateMessage,
  };
}
