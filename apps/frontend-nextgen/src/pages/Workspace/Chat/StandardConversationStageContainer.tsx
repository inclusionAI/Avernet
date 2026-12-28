import type { HumanIdentity } from '@/capabilities';
import { TaskEscortPanel } from '@/components/Workspace/TaskEscortPanel';
import { Button } from '@/components/ui';
import { useTaskEscortPanelNavigation } from '@/components/Workspace/TaskEscortPanel/useTaskEscortPanelNavigation';
import type { ConversationBotSection } from '@/domain/conversation/types';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { buildSingleChatBridgeRequest } from '@/hooks/singleChatBridgeRequest';
import { buildBotChatTarget } from '@/hooks/workspaceIdentityMapper';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import { chatBridge } from '@/services/workspace/chatBridge';
import { useChatBridge } from '@tc-chat/adapters';
import type { BridgeInputRef, ChatMessage, PanelHandle } from '@tc-chat/core';
import type { SenderRef } from '@tc-chat/ui/es/Sender';
import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { useBotChat } from '../hooks/useBotChat';
import { ChatHeaderActions } from './components/ChatHeaderActions';
import { ConversationHeaderPanels } from './components/ConversationHeaderPanels';
import { ConversationInteractiveStage } from './ConversationInteractiveStage';
import { OPERATOR_DEBUG_PRESENTATION, resolveConversationPresentation } from './conversationPresentation';
import { useChatEngineVersionNotice } from './hooks/useChatEngineVersionNotice';
import { useChatHeaderPanels } from './hooks/useChatHeaderPanels';
import { useConversationInteractiveChat } from './hooks/useConversationInteractiveChat';
import { useConversationSessionEdits } from './hooks/useConversationSessionEdits';
import type { ConversationSessionsModel } from './hooks/useConversationSessions.types';
import { useConversationViewer } from './hooks/useConversationViewer';
import { useSessionSwitchReset } from './hooks/useSessionSwitchReset';

interface StandardConversationStageContainerProps {
  bot: ChatBotView | null;
  session: BotChatSessionView | null;
  human: HumanIdentity | null;
  section: ConversationBotSection;
  /** 全量可单聊 Bot(管理 + 好友,模型选择器用)。 */
  chatBots: ChatBotView[];
  /** 对话页会话缓存/收藏/操作模型。 */
  sessions: ConversationSessionsModel;
  onOpenSessionList(): void;
  /** 把普通 Runtime 的请求中状态回传给页面，用于侧边栏当前会话 loading。 */
  onChatRequestingChange?(isRequesting: boolean): void;
  onHistorySnapshot?(userId: string, botId: string, sessionId: string, messages: ChatMessage[]): void;
  /** 复用共享运行时 operator-console，只开放消息发送。 */
  operatorDebug?: boolean;
  onExitOperatorDebug?(): void;
}

/**
 * 标准 Chat Runtime 容器；好友 Coding Bot 临时通过展示能力配置复用该容器。
 *
 * 自有 Coding Bot 仍必须和 CodingBotStageBoundary 互斥挂载，避免普通 Runtime 与
 * AIXCoding 子应用同时初始化。
 */
export function StandardConversationStageContainer({
  bot,
  session,
  human,
  section,
  chatBots,
  sessions,
  onOpenSessionList,
  onChatRequestingChange,
  onHistorySnapshot,
  operatorDebug = false,
  onExitOperatorDebug,
}: StandardConversationStageContainerProps): JSX.Element {
  const userId = human?.userId ?? null;
  const panelRef = useRef<PanelHandle | null>(null);
  const inputRef = useRef<SenderRef | null>(null);
  const botChat = useBotChat(bot, session, panelRef, undefined, userId, {
    subjectScoped: operatorDebug ? false : undefined,
    perfAction: 'send_msg',
  });

  useEffect(() => {
    if (onHistorySnapshot && userId && bot && session && botChat.historyReady) {
      onHistorySnapshot(userId, bot.botId, session.sessionId, botChat.chat.messages);
    }
  }, [onHistorySnapshot, userId, bot, session, botChat.historyReady, botChat.chat.messages]);

  const engineVersionNotice = useChatEngineVersionNotice({
    bot,
    section,
    origin: operatorDebug ? 'others' : 'mine',
    sessionId: botChat.historyReady === false ? null : session?.sessionId ?? null,
    userId,
  });
  const target = useMemo(() => (bot ? buildBotChatTarget(bot, session) : null), [bot, session]);
  const presentation = useMemo(
    () =>
      operatorDebug ? OPERATOR_DEBUG_PRESENTATION : resolveConversationPresentation(bot, botChat.connectionRuntime),
    [bot, botChat.connectionRuntime, operatorDebug],
  );

  useEffect(() => {
    onChatRequestingChange?.(botChat.chat.isRequesting);
    return () => onChatRequestingChange?.(false);
  }, [botChat.chat.isRequesting, onChatRequestingChange]);
  const sessionEdits = useConversationSessionEdits(userId);
  const viewer = useConversationViewer(human);

  const interactiveModel = useConversationInteractiveChat({
    target,
    viewer,
    authenticatedUserId: userId,
    authenticatedUserName: human?.displayName,
    authenticatedUserAvatarUrl: human?.avatarUrl,
    requesterIdentityId: userId,
    chatBots,
    selectedSession: session,
    botChat,
    panelRef,
    inputRef,
    sessions: sessionEdits,
    presentation,
    allowSessionMutations: !operatorDebug,
  });

  // 副屏桥注册:对齐旧 useWorkspace(bridge.submit → bot 单聊 chat.onRequest)。
  useChatBridge({
    bridge: chatBridge,
    chat: botChat.chat,
    panelRef,
    inputRef: inputRef as RefObject<BridgeInputRef | null>,
    buildRequestParams: (content) => buildSingleChatBridgeRequest(target?.id ?? null, content),
  });

  // /file 等面板唤起后切会话:输入清空/失效 chip/Escape 收起子面板。
  useSessionSwitchReset(session?.sessionId ?? null, interactiveModel.fileFeature.senderRef);

  const escortSessionKey = JSON.stringify([userId, bot?.botId, session?.botId, session?.sessionId]);
  const escortNavigation = useTaskEscortPanelNavigation(escortSessionKey);
  const workflowRunTriggerRef = useMemo(() => ({ current: null as HTMLElement | null }), [escortNavigation.history]);
  const [cardSessionKey, setCardSessionKey] = useState<string | null>(null);

  // 头部六图标域编排：收藏会话/会话管理/历史消息/资源管理/任务护航/副屏。
  const headerPanels = useChatHeaderPanels({
    bot,
    beforeEscortClose: escortNavigation.requestClose,
    historyReady: botChat.historyReady,
    session: interactiveModel.selectedSession,
    userId,
    messages: botChat.chat.messages,
    panelRef,
    section,
    botId: bot?.botId ?? null,
    toggleFavorite: sessions.favorites.toggleFavorite,
    favoritePending: sessions.favorites.isPending,
    openFileDrawer: interactiveModel.fileFeature.openFileDrawer,
    closeFileDrawer: interactiveModel.fileFeature.closeFileDrawer,
    fileDrawerOpen: interactiveModel.fileFeature.fileDrawerOpen,
    sidePaneEnabled: presentation.sidePane,
  });
  const openWorkflowRun = (reference: WorkflowRunReference) => {
    const trigger = document.activeElement;
    escortNavigation.openRun(reference, () => {
      if (trigger instanceof HTMLElement && trigger.matches('[data-workflow-run-trigger]')) {
        workflowRunTriggerRef.current = trigger;
      }
      setCardSessionKey(escortSessionKey);
      headerPanels.showPanel('escort');
    });
  };
  const cardLayout = cardSessionKey === escortSessionKey && headerPanels.openPanel === 'escort';
  const toggleFileDrawer = () => {
    if (!presentation.resourceManager) return;
    if (interactiveModel.fileFeature.fileDrawerOpen) interactiveModel.fileFeature.closeFileDrawer();
    else
      headerPanels.runAfterEscortClose(() => {
        headerPanels.resetAll();
        // 副屏让位：副屏为 AppShell 悬浮层，展开时整条覆盖右缘面板让位区（chat-header-panels 互斥）。
        headerPanels.dismissSidePaneForPanels();
        interactiveModel.fileFeature.openFileDrawer();
      });
  };
  const toggleSidePane = () => headerPanels.runAfterEscortClose(headerPanels.toggleSidePane);
  const headerActions = operatorDebug ? undefined : (
    <ChatHeaderActions
      favorites={headerPanels.favorites}
      openPanel={headerPanels.openPanel}
      onTogglePanel={(kind) => {
        if (kind === 'escort' && headerPanels.openPanel !== 'escort') {
          setCardSessionKey(null);
          workflowRunTriggerRef.current = null;
        }
        headerPanels.togglePanel(kind);
      }}
      fileDrawerOpen={interactiveModel.fileFeature.fileDrawerOpen}
      onToggleFileDrawer={toggleFileDrawer}
      showResourceManager={presentation.resourceManager}
      sidePaneOpen={headerPanels.sidePaneOpen}
      showSidePane={presentation.sidePane}
      sidePaneDisabled={headerPanels.sidePaneDisabled}
      onToggleSidePane={toggleSidePane}
      notice={engineVersionNotice.notice}
    />
  );
  const headerRightPanel = operatorDebug ? undefined : (
    <ConversationHeaderPanels headerPanels={headerPanels} session={interactiveModel.selectedSession} />
  );

  return (
    <div className="relative flex min-h-0 min-w-0 flex-1 flex-col" data-workflow-run-layout={cardLayout}>
      {operatorDebug ? (
        <div className="flex items-center justify-between gap-3 border-b border-warning/30 bg-warning/10 px-4 py-2 text-sm">
          <span>正在以运维身份调试此共享会话；消息将写入该会话。</span>
          <Button type="button" variant="ghost" size="sm" className="shrink-0" onClick={onExitOperatorDebug}>
            退出调试
          </Button>
        </div>
      ) : null}
      <div className="relative flex min-h-0 min-w-0 flex-1">
        <ConversationInteractiveStage
          model={interactiveModel}
          onOpenSessionList={onOpenSessionList}
          onOpenWorkflowRun={openWorkflowRun}
          headerActions={headerActions}
          headerRightPanels={headerRightPanel}
          highlightMessageId={headerPanels.highlightMessageId}
          sidePaneOpen={headerPanels.sidePaneOpen}
          onToggleSidePane={toggleSidePane}
          onSidePaneIsOpenChange={headerPanels.onSidePaneIsOpenChange}
        />
      </div>
      <TaskEscortPanel
        key={escortSessionKey}
        open={!operatorDebug && headerPanels.openPanel === 'escort'}
        history={escortNavigation.history}
        onClose={headerPanels.closePanel}
        botName={bot?.displayName}
        returnFocusRef={workflowRunTriggerRef}
        reserveChatSpace={cardLayout}
      />
      {engineVersionNotice.dialogs}
    </div>
  );
}
