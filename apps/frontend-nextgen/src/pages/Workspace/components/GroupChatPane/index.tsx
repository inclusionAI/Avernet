import { ChatLayoutPanelSlot } from '@/components/Workspace/ChatLayoutPanelSlot';
import '@/components/Workspace/ChatPanel/ChatPanel.css';
import { usePersistentChatLayoutPanelHost } from '@/components/Workspace/PersistentChatLayoutPanelHost';
import { SidePanelCollapseButton } from '@/components/Workspace/SidePanelCollapseButton';
import { TaskLinkedSession } from '@/components/Workspace/TaskLinkedSession';
import { filterVisibleGroupMessages } from '@/pages/Workspace/hooks/groupChatHistoryUtils';
import { useCollabPanel } from '@/pages/Workspace/hooks/useCollabPanel';
import { useGroupTaskExecution } from '@/pages/Workspace/hooks/useGroupTaskExecution';
import { useMessageAreaSkeleton } from '@/pages/Workspace/hooks/useMessageAreaSkeleton';
import { useMessageEdit } from '@/pages/Workspace/hooks/useMessageEdit';
import { useMessageInteractions } from '@/pages/Workspace/hooks/useMessageInteractions';
import { useTaskSidePanelStore } from '@/stores/taskSidePanelStore';
import { ChatLayout } from '@tc-chat/ui/es/ChatLayout';
import { useEffect, useMemo, useState } from 'react';
import { GroupHeader } from '../GroupHeader';
import { ComposerStatusBar } from './ComposerStatusBar';
import { FuseSlot } from './FuseSlot';
import { GroupChatCollabPanel } from './GroupChatCollabPanel';
import { GroupChatComposer } from './GroupChatComposer';
import { GroupChatMessageArea } from './GroupChatMessageArea';
import type { GroupChatPaneProps } from './GroupChatPane.types';
import { GroupChatPlaceholder } from './GroupChatPlaceholder';
import { GroupExecApprovalPanel } from './GroupExecApprovalPanel';
import { GroupQuestionPanel } from './GroupQuestionPanel';
import { SpeakingLeaseStrip } from './SpeakingLeaseControl';
import { buildGroupMentionConfig, isHumanOnlyMention } from './mentionHelpers';
import { useGroupChatPaneActions } from './useGroupChatPaneActions';
export { resolveSender } from './messageHelpers';
export function GroupChatPane(props: GroupChatPaneProps) {
  const {
    group,
    submitPanelMessage,
    submitTaskExecutionMessage,
    appendAssistantMessage = () => {},
    streamAssistantMessage,
    session,
    activeIdentity,
    updateMemberMode,
    updateMemberScope,
    chat,
    questions,
    execApprovals, speakingLease,
    supportState,
    connectionStatus,
    historyOnly = false,
    groupBootstrapProcessing = false,
    send,
    abortBot,
    abortingBotIds,
    queuedDeliveries,
    processingDeliveries,
    cancellingDeliveryIds,
    cancelDelivery,
    reconnect,
    onOpenSessionList,
    reloadHistory,
    hasMoreHistory,
    isLoadingMoreHistory,
    onLoadMoreHistory,
    canManageGroup,
    activePanel,
    onTogglePanel,
    favorites,
    sidePaneOpen,
    sidePaneDisabled,
    onToggleSidePane,
    onSidePaneIsOpenChange,
    highlightMessageId,
    onRequestDissolve,
    onRequestShareGroup,
    onRequestShareSession,
    panelRef,
    inputRef,
    chatBridge,
    userAvatarUrl,
    userIdentityId,
    userIdentityName,
  } = props;
  const persistentPanelHost = usePersistentChatLayoutPanelHost();
  const linkedSession = useTaskSidePanelStore((state) => state.linkedSession);
  const closeLinkedSession = useTaskSidePanelStore((state) => state.closeLinkedSession);

  const collabPanel = useCollabPanel(
    session,
    activeIdentity ?? null,
    updateMemberMode ?? (() => Promise.resolve(false)),
    userIdentityId,
    userIdentityName,
    updateMemberScope,
    props.identityLocked,
  );
  const messages = filterVisibleGroupMessages(chat.messages ?? []);
  const isRequesting = !!chat.isRequesting;
  // 消息区两态强制（Spec AC-2，预览反馈第五轮）：空消息一律骨架屏，确认后的真空会话才显示空态。
  const isLoadingHistory = useMessageAreaSkeleton({
    messages, status: connectionStatus, historyOnlyReady: historyOnly && supportState.phase === 'ready',
  });
  const messageInteractions = useMessageInteractions({
    sessionId: session?.sessionId,
    messages,
    isRequesting,
  });
  const mentionConfig = useMemo(
    () =>
      activeIdentity?.kind === 'user'
        ? buildGroupMentionConfig(session?.participants ?? [], {
            groupKind: group?.kind,
            excludedActorIds: activeIdentity.id ? [activeIdentity.id] : [],
          })
        : undefined,
    [activeIdentity?.id, activeIdentity?.kind, group?.kind, session?.participants],
  );

  const taskExecution = useGroupTaskExecution({
    group,
    session,
    activeIdentity,
    panelRef,
    submitPanelMessage,
    submitTaskExecutionMessage,
    appendAssistantMessage,
    streamAssistantMessage,
  });
  const [draft, setDraft] = useState('');
  const [lastSentMentions, setLastSentMentions] = useState<string[]>([]);
  const { editingMessageId, editMessage, cancelEdit, finishEdit } = useMessageEdit({
    sessionId: session?.sessionId,
    isRequesting,
    onDraftChange: setDraft,
    inputRef,
  });
  useEffect(() => {
    setDraft('');
    setLastSentMentions([]);
    panelRef.current?.closePanelForce();
  }, [session?.sessionId, panelRef]);
  const { insertDraft, handlePanelAction, quoteSelectedMessage, explainSelectedMessage, handleGroupSend } =
    useGroupChatPaneActions({
      group,
      session,
      messages,
      interactions: messageInteractions,
      onDraftChange: setDraft,
      onSend: send,
      onLastSentMentionsChange: setLastSentMentions,
      finishEdit,
      inputRef,
      userAvatarUrl,
      userIdentityId,
      userIdentityName,
    });
  if (!group) return <GroupChatPlaceholder onOpenSessionList={onOpenSessionList} />;

  const showError = supportState.phase === 'error';
  const isWaitingForBot = !isHumanOnlyMention(lastSentMentions, session?.participants ?? []);

  // 输入框可见性（与下方 GroupChatComposer 渲染条件同源）：空态行动区仅在可发送视角提供。
  const composerVisible = !!session && !historyOnly && activeIdentity?.kind !== 'bot' && !collabPanel.humanAbsentOnly;
  const statusBarVisible = composerVisible && collabPanel.humanJoined && !collabPanel.botActorId;

  return (
    // relative 供副屏右上「收起」悬浮钮绝对定位（SidePanelCollapseButton）。
    <section className="relative flex min-w-0 flex-1 flex-col bg-background">
      <ChatLayout className="workspace-chat-panel-layout min-h-0 flex-1">
        {linkedSession ? (
          <TaskLinkedSession target={linkedSession} userId={userIdentityId ?? undefined} onClose={closeLinkedSession} />
        ) : (
          <>
        <GroupHeader
          selectedGroup={group}
          selectedSession={session}
          activeIdentity={activeIdentity ?? null}
          connectionStatus={connectionStatus}
          historyOnly={historyOnly}
          onOpenSessionList={onOpenSessionList}
          onLocateSession={props.onLocateSession}
          canManageGroup={canManageGroup}
          activePanel={activePanel}
          onTogglePanel={onTogglePanel}
          favorites={favorites}
          sidePaneOpen={sidePaneOpen}
          sidePaneDisabled={sidePaneDisabled}
          onToggleSidePane={onToggleSidePane}
          onRequestDissolve={onRequestDissolve}
          onRequestShareGroup={onRequestShareGroup}
          onRequestShareSession={onRequestShareSession}
        />
        <GroupChatMessageArea
          session={session}
          group={group}
          isLoadingHistory={isLoadingHistory && !groupBootstrapProcessing && !(historyOnly && showError)}
          groupBootstrapProcessing={groupBootstrapProcessing}
          showError={showError}
          supportError={supportState.error}
          reloadHistory={reloadHistory}
          messages={messages}
          isBotResponding={isRequesting && isWaitingForBot}
          hasMoreHistory={hasMoreHistory}
          isLoadingMoreHistory={isLoadingMoreHistory}
          onLoadMoreHistory={onLoadMoreHistory}
          highlightMessageId={highlightMessageId}
          interactions={messageInteractions}
          userAvatarUrl={userAvatarUrl}
          userIdentityId={userIdentityId}
          userIdentityName={userIdentityName}
          viewerKind={activeIdentity?.kind ?? null}
          canMention={!!mentionConfig}
          onQuoteSelected={quoteSelectedMessage}
          onExplainSelected={explainSelectedMessage}
          onEditMessage={editMessage}
          onInsertDraft={composerVisible ? insertDraft : undefined}
        />
        <GroupChatCollabPanel
          connected={connectionStatus === 'connected'}
          group={group}
          panel={collabPanel}
          session={session}
          messages={messages}
          abortingBotIds={abortingBotIds}
          abortBot={abortBot}
          queuedDeliveries={queuedDeliveries}
          processingDeliveries={processingDeliveries}
          cancellingDeliveryIds={cancellingDeliveryIds}
          onCancelDelivery={cancelDelivery}
        />
        {/* ask_user 问答面板：仅 Human 视角挂载（Bot 不代答）。不参与 composerVisible 的
            humanAbsentOnly 条件——Human 未加入但其拥有的 Bot 仍在会话内时仍可作答，授权由 BCS 校验。
            Spec：面板位于输入区域上方，不替代、也不随问答待处理禁用普通聊天输入框。 */}
        {session && activeIdentity?.kind === 'user' && execApprovals ? (
          <GroupExecApprovalPanel model={execApprovals} participants={session.participants} />
        ) : null}
        {session && activeIdentity?.kind === 'user' && questions ? (
          <GroupQuestionPanel model={questions} participants={session.participants} />
        ) : null}
        {/* 输入框仅在 human 视角显示：Bot 视角由协作面板控制发言；Human absent 时由「加入」条接管。
            帽条（发言模式/连接状态）与输入卡同层紧贴渲染（design 决策 7/8），与 humanAbsentOnly 互斥；
            横向 padding 收敛到本容器（GroupChatComposer 根节点不再自带 px），保证帽条 w-[calc(100%-26px)]
            以输入卡实际宽度为基准每侧窄 13px，且 py 零残留使帽条紧贴卡片顶。 */}
        {composerVisible ? (
          <div className="flex flex-col px-3 pb-2 sm:px-6 sm:pb-2.5">
            {/* 帽条承载「退出会话」，仅 human 视角已加入（present）时渲染（同原 LeaveBar 可见条件）。 */}
            {statusBarVisible ? (
              <ComposerStatusBar
                connectionStatus={connectionStatus}
                humanName={collabPanel.humanName}
                viewScope={collabPanel.humanViewScope}
                switchingViewScope={collabPanel.switchingViewScope}
                onViewScopeChange={(scope) => void collabPanel.setViewScope(scope)}
                onLeave={() => collabPanel.leaveSession()}
                onReconnect={() => { void reconnect(); }}
              />
            ) : null}
            {/* caller 帽条：上方还有发言模式帽条时收掉顶圆角，方角密接——堆叠态下接缝处
                不应出现圆角缺口（与 ComposerStatusBar 的「仅最上条顶圆角」帽条几何保持一致）。 */}
            <SpeakingLeaseStrip model={speakingLease} topRounded={!statusBarVisible} />
            <GroupChatComposer
              session={session}
              groupKind={group.kind}
              connectionStatus={connectionStatus}
              mentionConfig={mentionConfig}
              onSend={speakingLease?.composeSender(handleGroupSend) ?? handleGroupSend}
              draft={draft}
              onDraftChange={setDraft}
              inputRef={inputRef}
              execution={taskExecution}
              quote={messageInteractions.quote}
              onClearQuote={messageInteractions.clearQuote}
              editingMessageId={editingMessageId}
              onCancelEdit={cancelEdit}
            />
          </div>
        ) : null}
          </>
        )}
        {/* 协作群副屏加宽至 480，且仅由顶栏或悬浮按钮关闭。 */}
        <ChatLayoutPanelSlot
          ref={panelRef}
          onAction={handlePanelAction}
          bridge={chatBridge}
          panelWidth={480}
          dismissOnOutside={false}
          onOpenStateChange={onSidePaneIsOpenChange}
        />
      </ChatLayout>
      {!persistentPanelHost && sidePaneOpen && onToggleSidePane ? (
        <SidePanelCollapseButton onClick={onToggleSidePane} />
      ) : null}
      {session && (
        <FuseSlot
          group={group}
          session={session}
          sessionId={session.sessionId}
          viewerName={activeIdentity?.displayName}
        />
      )}
    </section>
  );
}
export type { GroupChatPaneProps } from './GroupChatPane.types';
export default GroupChatPane;
