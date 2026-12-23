import { getCapabilities } from '@/capabilities';
import { Button } from '@/components/ui';
import { ChatMessageSkeleton } from '@/components/Workspace/ChatPanel/ChatMessageSkeleton';
import { UserMessageText } from '@/components/Workspace/ChatPanel/UserMessageText';
import { codeBlockPlugin } from '@/components/Workspace/CodeBlock';
import { ThinkingRow, ToolStepsBlock, toolStepsPlugin } from '@/components/Workspace/ToolSteps';
import {
  MessageCopyAction,
  MessageInteractionToolbar,
  MessageSelectionToolbar,
  type MessageFeedbackSlotProps,
} from '@/components/Workspace/MessageInteractionToolbar';
import type { ChatMessageFeedbackContext } from '@/components/Workspace/ChatPanel/chatPanelContracts';
import { getPrevUserMessageIndex } from '@/utils/messageFeedbackContent';
import { CHAT_MESSAGE_MAX_WIDTH, getMessageSpacingClass } from '@/components/Workspace/messagePresentation';
import { MessageSenderLayout, MessageSenderMeta } from '@/components/Workspace/MessageSenderMeta';
import { workflowRunAixUiPlugin } from '@/components/Workspace/WorkflowRunCard/markdownPlugin';
import { WorkflowRunMessageScope, workflowRunRenderers } from '@/components/Workspace/WorkflowRunCard/messageRenderers';
import {
  projectWorkflowRunMessages,
  type WorkflowRunReference,
} from '@/domain/workflowRunCard';
import { useHistoryPrependAnchor } from '@/pages/Workspace/hooks/useHistoryPrependAnchor';
import type { MessageInteractions } from '@/pages/Workspace/hooks/useMessageInteractions';
import { getLatestUserMessageId, getMessageText, readSelectionTextOrNotify } from '@/pages/Workspace/hooks/useMessageInteractions';
import { useStickToBottom } from '@/pages/Workspace/hooks/useStickToBottom';
import type { Block, ChatMessage } from '@tc-chat/core';
import { Bubble } from '@tc-chat/ui/es/Bubble';
import { ChatLayout } from '@tc-chat/ui/es/ChatLayout';
import { fileRefPlugin } from '@tc-chat/ui/es/MarkdownRender';
import { SystemNotice } from '@tc-chat/ui/es/SystemNotice';
import { ArrowDown } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, type MutableRefObject, type ReactNode } from 'react';
import { ChatRunIndicator } from './ChatRunIndicator';

// Workflow cards stay as before; thinking and tool steps are shown as folded one-line rows.
const chatRenderers = { ...workflowRunRenderers, thinking: ThinkingRow, tool_execution: ToolStepsBlock };

interface ChatMessageListProps {
  messages: ChatMessage[];
  authenticatedUserId?: string | null;
  conversationKey?: string;
  /** Bot 单聊反馈上下文（点赞/点踩）：缺省不渲染反馈按钮（只读视图/群聊/客服）。 */
  feedbackContext?: ChatMessageFeedbackContext | null;
  onOpenWorkflowRun?: (reference: WorkflowRunReference) => void;
  isRequesting: boolean;
  isLoadingMessages: boolean;
  interactions: MessageInteractions;
  onStop: () => void;
  onEditMessage: (message: ChatMessage) => void;
  onQuoteSelected: (text: string) => void;
  onExplainSelected: (text: string) => void;
  resolveSender: (message: ChatMessage) => { name: string; avatar: ReactNode };
  getMessageTime: (message: ChatMessage) => string | undefined;
  getMessageBlocks: (message: ChatMessage) => Block[];
  hasMoreHistory?: boolean;
  isLoadingMoreHistory?: boolean;
  onLoadMoreHistory?: () => void;
  readOnly?: boolean;
  /** 空态占位（字符串或富化节点，真空会话确认后渲染）；缺省回退只读/交互两句灰字。 */
  emptyPlaceholder?: ReactNode;
  /** 待定位高亮的消息 id（历史面板结果点击）：滚动至该消息并短暂高亮（chat-header-panels）。 */
  highlightMessageId?: string | null;
}

export function ChatMessageList({
  messages,
  authenticatedUserId,
  conversationKey = '',
  feedbackContext,
  onOpenWorkflowRun,
  isRequesting,
  isLoadingMessages,
  interactions,
  onStop,
  onEditMessage,
  onQuoteSelected,
  onExplainSelected,
  resolveSender,
  getMessageTime,
  getMessageBlocks,
  hasMoreHistory,
  isLoadingMoreHistory,
  onLoadMoreHistory,
  readOnly = false,
  emptyPlaceholder,
  highlightMessageId,
}: ChatMessageListProps) {
  const projected = useMemo(() => projectWorkflowRunMessages(messages, getMessageBlocks), [messages, getMessageBlocks]);
  const latestUserMessageId = getLatestUserMessageId(messages);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  // BubbleList（ChatLayout.List 内核）的 isStreaming 贴底 effect 不随流式内容增长重跑
  //（依赖只有 messages.length），流式结束后的最终渲染/图片加载/输入框增高也不跟随；
  // 应用层补跟随：用户在底部附近时任何内容增高都持续贴底。
  const listRootRef = useRef<HTMLDivElement | null>(null);
  useStickToBottom(listRootRef);
  const setListRootRef = useCallback(
    (node: HTMLDivElement | null) => {
      listRootRef.current = node;
      (interactions.rootRef as MutableRefObject<HTMLDivElement | null>).current = node;
      // 流正文观察根登记（性能打点桥；Open Core 默认 no-op、实现方自持最新根策略）。
      getCapabilities().perfTelemetry.markStreamBodyRoot(node);
    },
    [interactions.rootRef],
  );

  const loadMoreWithAnchor = useHistoryPrependAnchor(messages, listRootRef, onLoadMoreHistory);

  // 定位高亮（历史消息面板结果点击）：滚动至目标消息行并呈现高亮态；id 清空或消息不在已载入范围则不动作。
  useEffect(() => {
    if (!highlightMessageId || !listRootRef.current) return;
    const target = listRootRef.current.querySelector(`[data-message-id="${highlightMessageId}"]`);
    if (target instanceof HTMLElement) target.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [highlightMessageId]);

  const getCurrentMessageText = (messageId: string, fallbackText: string) => {
    const currentMessage = messagesRef.current.find((message) => message.id === messageId);
    return currentMessage ? getMessageText(currentMessage) : fallbackText;
  };

  return (
    <div
      ref={setListRootRef}
      data-workspace-message-list="single-chat"
      className="flex min-h-0 flex-1 flex-col bg-background"
    >
      {isLoadingMessages ? (
        <ChatMessageSkeleton />
      ) : (
        <div data-workspace-message-scroll-region="single-chat" className="flex min-h-0 flex-1 flex-col">
          <WorkflowRunMessageScope
            authenticatedUserId={authenticatedUserId}
            conversationKey={conversationKey}
            onOpenWorkflowRun={onOpenWorkflowRun}
          >
            <ChatLayout.List
              className="h-full bg-background px-3 py-3 sm:py-4 sm:pl-14 sm:pr-3"
              messages={messages}
              computeItemKey={(message) => message.id}
              isStreaming={isRequesting}
              followOutput="auto"
              hasMore={hasMoreHistory}
              isLoadingMore={isLoadingMoreHistory}
              onLoadMore={loadMoreWithAnchor}
              emptyPlaceholder={emptyPlaceholder ?? (readOnly ? '暂无历史消息' : '发送一条消息开始对话')}
              renderItem={(message, index) => {
                if (message.role === 'system') {
                  // dmore 系统消息：居中弱化纯文字条（12px 弱灰），无 severity 图标。
                  return (
                    <SystemNotice showIcon={false} className="text-content-soft">
                      {message.content}
                    </SystemNotice>
                  );
                }
                const isLastMessage = index === messages.length - 1;
                const blocks = projected.get(message.id);
                if (!blocks) return null; // A duplicate-only run receipt has no visible row or toolbar.
                const sender = resolveSender(message);
                const messageText = getMessageText(message);
                // Project every user text block, but collapse only single-text messages.
                // Copy/edit below intentionally retain the original message.
                const userText =
                  message.role === 'user'
                    ? (text: string) => (
                        <UserMessageText
                          content={text}
                          collapsible={blocks.length === 1 && blocks[0].type === 'text'}
                          forceExpanded={isRequesting && message.id === latestUserMessageId}
                        />
                      )
                    : undefined;
                // 点赞/点踩反馈槽位（wire-bot-message-feedback）：仅 Bot 单聊且非只读时装配；
                // 落位气泡下方常显操作行（MessageCopyAction 行）而非 Bubble actions 悬浮槽
                // ——悬浮槽 hover 消失、且与常显行重叠（实测修正）。
                // 配对取该 assistant 消息之前最近一条 user 消息作为被评价的提问上下文，
                // 找不到（Bot 主动开场等）由后端必填契约空串兜底。
                let feedbackSlot: MessageFeedbackSlotProps | undefined;
                if (feedbackContext && !readOnly && message.role === 'assistant') {
                  const prevUserIndex = getPrevUserMessageIndex(messages, index);
                  const prevUser = prevUserIndex >= 0 ? messages[prevUserIndex] : undefined;
                  feedbackSlot = {
                    messageId: message.id,
                    messageContent: messageText,
                    blocks: message.blocks,
                    userMessageId: prevUser?.id,
                    userMessageContent: prevUser ? getMessageText(prevUser) : undefined,
                    sessionKey: feedbackContext.sessionKey,
                    botId: feedbackContext.botId,
                    ownerId: feedbackContext.ownerId,
                    disabled: isLastMessage && isRequesting,
                  };
                }
                return (
                  // 分组间距(mb-4/mb-6)落在消息项外壳：操作行随内容列渲染在气泡紧下方，
                  // 不再隔着 mb 间距悬浮（dmore 实测：操作图标 x=36 与正文左对齐、距正文 ~8px）。
                  <div
                    data-message-id={message.id}
                    className={`group relative rounded-lg transition-colors ${
                      message.id === highlightMessageId ? 'bg-selected' : ''
                    } ${getMessageSpacingClass(messages, index)}`}
                  >
                    <MessageSenderLayout
                      avatar={sender.avatar}
                      align={message.role === 'user' ? 'right' : 'left'}
                      meta={
                        <MessageSenderMeta
                          name={sender.name}
                          time={getMessageTime(message)}
                          align={message.role === 'user' ? 'right' : 'left'}
                        />
                      }
                    >
                      <Bubble
                        className="message-bubble-compact [--aix-markdown-font-size:13px] [--aix-font-size-base:13px]"
                        sender={{
                          role: message.role,
                          align: message.role === 'user' ? 'right' : 'left',
                          name: undefined,
                          bubbleColor: message.role === 'user' ? 'hsl(var(--muted))' : undefined,
                          // The SDK treats assistant maxWidth as a fixed width. Keep the timeline inside
                          // the available chat column on mobile as well as beside the detail drawer.
                          maxWidth: CHAT_MESSAGE_MAX_WIDTH,
                        }}
                        timestamp={undefined}
                        blocks={blocks}
                        renderers={chatRenderers}
                        preset="openclaw"
                        renderText={userText}
                        markdown={{ preset: 'full', extensions: [workflowRunAixUiPlugin, fileRefPlugin, codeBlockPlugin, toolStepsPlugin] }}
                        isStreaming={isLastMessage && isRequesting && message.role === 'assistant'}
                        actions={
                          message.role === 'assistant' ? (
                            <MessageInteractionToolbar
                              onEdit={readOnly ? undefined : () => onEditMessage(message)}
                              isEditable={false}
                              showCopy={false}
                              onCopy={() => interactions.copyText(getCurrentMessageText(message.id, messageText))}
                              isStreaming={!readOnly && isLastMessage && isRequesting}
                              onStop={readOnly ? undefined : onStop}
                            />
                          ) : undefined
                        }
                      />
                      <MessageCopyAction
                        testId={`message-copy-action-${message.id}`}
                        align={message.role === 'user' ? 'right' : 'left'}
                        withinContentColumn
                        feedback={feedbackSlot}
                        onCopy={() => interactions.copyText(getCurrentMessageText(message.id, messageText))}
                        onQuote={readOnly ? undefined : () => {
                          const text = readSelectionTextOrNotify(interactions.selection, '引用');
                          if (text) onQuoteSelected(text);
                        }}
                        onExplain={readOnly ? undefined : () => {
                          const text = readSelectionTextOrNotify(interactions.selection, '解释');
                          if (text) onExplainSelected(text);
                        }}
                        onEdit={readOnly ? undefined : () => onEditMessage(message)}
                        isEditable={
                          !readOnly &&
                          message.role === 'user' &&
                          message.id === latestUserMessageId &&
                          Boolean(messageText.trim())
                        }
                      />
                    </MessageSenderLayout>
                  </div>
                );
              }}
            />
          </WorkflowRunMessageScope>
        </div>
      )}
      {!readOnly && isRequesting ? <ChatRunIndicator /> : null}
      <MessageSelectionToolbar
        selection={interactions.selection}
        onCopy={(text) => interactions.copyText(text, '选中文本')}
        onQuote={readOnly ? undefined : onQuoteSelected}
        onExplain={readOnly ? undefined : onExplainSelected}
      />
      {interactions.unreadCount > 0 ? (
        // dmore 回底按钮：38×38 白底圆形图标件（artboard-005/006 Container w38 r-full bg-white），
        // 右下角浮动；unread 计数以徽标角标保留既有 markRead 语义，行为零变更。
        <div className="absolute bottom-4 right-6 z-10">
          <Button
            variant="ghost"
            onClick={interactions.markRead}
            aria-label={`回到底部，${interactions.unreadCount} 条新消息`}
            className="relative size-[38px] rounded-full bg-background p-0 text-muted-foreground shadow-md hover:bg-background"
          >
            <ArrowDown className="h-4 w-4" aria-hidden="true" />
            {interactions.unreadCount > 0 ? (
              <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] font-medium leading-4 text-primary-foreground">
                {interactions.unreadCount}
              </span>
            ) : null}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
