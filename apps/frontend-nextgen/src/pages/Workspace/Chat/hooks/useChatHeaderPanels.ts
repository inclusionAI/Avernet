import type { ConversationBotSection } from '@/domain/conversation';
import { useSessionTaskPanelBootstrap } from '@/hooks/useSessionTaskPanelBootstrap';
import { useSessionTaskPanelTab } from '@/hooks/useSessionTaskPanelTab';
import { createBotTaskHistoryReader } from '@/services/tasks/panel/taskPanelHistoryAdapter';
import {
  markTaskNavigationRouteHydrated,
  shouldPreserveTaskPanelForSession,
} from '@/services/tasks/taskConversationNavigation';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import type { ChatMessage, PanelHandle } from '@tc-chat/core';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { UseSessionHistorySearchModel } from './sessionHistorySearchModel';
import { useSessionHistorySearchModel } from './sessionHistorySearchModel';
import { reopenSidePaneTabsFromMessages, sessionHasSidePaneContent } from './sidePaneContent';
import { useSidePanePanelMutex } from './sidePanePanelMutex';

export type { UseSessionHistorySearchModel } from './sessionHistorySearchModel';
export { reopenSidePaneTabsFromMessages, sessionHasSidePaneContent } from './sidePaneContent';

export type ChatHeaderPanelKind = 'detail' | 'history' | 'escort';

export interface ChatHeaderFavoritesModel {
  favorite: boolean;
  disabled: boolean;
  onToggle: () => void;
}

export interface UseChatHeaderPanelsOptions {
  session: BotChatSessionView | null;
  bot?: ChatBotView | null;
  userId: string | null;
  messages: ChatMessage[];
  /** 副屏 handle（与 ChatPanel panelRef 同源）。 */
  panelRef: React.RefObject<PanelHandle | null>;
  /** 当前选中会话的目录 section + botId（收藏切换需要）。 */
  section: ConversationBotSection;
  botId: string | null;
  /** 收藏模型（页面既有 useConversationSessions.favorites）。 */
  toggleFavorite: (botId: string, section: ConversationBotSection, sessionId: string) => Promise<boolean>;
  favoritePending: (botId: string, section: ConversationBotSection, sessionId: string) => boolean;
  openFileDrawer: () => void;
  closeFileDrawer: () => void;
  fileDrawerOpen: boolean;
  /** 是否启用任务副屏及其进入会话自动恢复逻辑。 */
  sidePaneEnabled?: boolean;
  /** 普通单聊先完成历史读取，再恢复任务副屏，避免首屏并发全量任务查询。 */
  historyReady?: boolean;
  /** Guard before leaving the embedded editor; Bot/session resets deliberately bypass it. */
  beforeEscortClose?: (proceed: () => void) => void;
}

export interface UseChatHeaderPanelsResult {
  /** 当前互斥开合中的面板；资源面板开合用 fileDrawerOpen 表达。 */
  openPanel: ChatHeaderPanelKind | null;
  togglePanel: (kind: ChatHeaderPanelKind) => void;
  closePanel: () => void;
  runAfterEscortClose: (proceed: () => void) => void;
  /** 右缘域面板（资源抽屉含）即将展开前的副屏让位：收起副屏并记录回开标记，面板全收后自动回开。 */
  dismissSidePaneForPanels: () => void;
  /** 关闭右缘面板与文件副屏（切换会话等场景复位）。 */
  resetAll: () => void;
  favorites: ChatHeaderFavoritesModel;
  /** 副屏真实开合态（ChatLayoutPanelSlot onIsOpenChange 同步；toggle 乐观翻转其后纠偏）。 */
  sidePaneOpen: boolean;
  /** 会话无副屏内容（消息无 <AixUI type="panel">）时 Monitor 图标禁用，toggle 空转。 */
  sidePaneDisabled: boolean;
  toggleSidePane: () => void;
  /** 真实开合同步入口（接线至 ChatLayoutPanelSlot onOpenStateChange）。 */
  onSidePaneIsOpenChange: (open: boolean) => void;
  historySearch: UseSessionHistorySearchModel;
  /** 点击搜索结果后待定位高亮的 messageId（3s 后自动清除）。 */
  highlightMessageId: string | null;
  locateMessage: (messageId: string) => void;
}

const HIGHLIGHT_TIMEOUT_MS = 3000;

export function useChatHeaderPanels(options: UseChatHeaderPanelsOptions): UseChatHeaderPanelsResult {
  const { session, messages, panelRef } = options;
  const sessionId = session?.sessionId ?? null;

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
      if (openPanel === 'escort' && options.beforeEscortClose) options.beforeEscortClose(proceed);
      else proceed();
    },
    [openPanel, options.beforeEscortClose],
  );
  const togglePanel = useCallback(
    (kind: ChatHeaderPanelKind) =>
      runAfterEscortClose(() => {
        setOpenPanel((current) => {
          const next = current === kind ? null : kind;
          if (next !== null) {
            options.closeFileDrawer();
            sidePaneMutex.dismissSidePaneForPanels();
            if (next === 'escort') setSidePaneOpen(false);
          }
          return next;
        });
      }),
    [options.closeFileDrawer, sidePaneMutex, runAfterEscortClose],
  );
  const closePanel = useCallback(() => runAfterEscortClose(() => setOpenPanel(null)), [runAfterEscortClose]);
  const onSidePaneIsOpenChange = useCallback(
    (open: boolean) => {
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
    [openPanel, panelRef, runAfterEscortClose, sidePaneMutex],
  );
  const resetAll = useCallback(() => {
    setOpenPanel(null);
    options.closeFileDrawer();
  }, [options]);

  const sessionKey = JSON.stringify([options.botId, session?.botId, sessionId]);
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
