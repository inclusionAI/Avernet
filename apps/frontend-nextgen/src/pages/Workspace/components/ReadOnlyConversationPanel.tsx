// 通用只读会话面板(origin=others):只渲染历史消息区,不感知具体引擎,
// 也不负责加载(状态由 useConversationHistory 等 Hook 注入)。
// 结构自 BotFriendReadOnlyPanel 迁移而来;旧面板及其 Bot 身份分支已于
// workspace-conversation-navigation-refactor Task 10 删除,本组件是唯一只读入口。
import { Avatar, Button, Empty } from '@/components/ui';
import { ChatMessageList } from '@/components/Workspace/ChatPanel/ChatMessageList';
import { ChatPanelHeader } from '@/components/Workspace/ChatPanel/ChatPanelHeader';
import { getMessageBlocks, getMessageTime } from '@/components/Workspace/ChatPanel/chatPanelPresentation';
import type { ConversationUserView } from '@/domain/conversation/types';
import { useMessageInteractions } from '@/pages/Workspace/hooks/useMessageInteractions';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import type { ConversationTarget } from '@/services/workspace/workspaceModel';
import type { ChatMessage } from '@tc-chat/core';
import { ChatLayout } from '@tc-chat/ui/es/ChatLayout';
import { History, Info } from 'lucide-react';
import { useSessionInitiators } from '../Chat/hooks/useSessionInitiators';

export interface ReadOnlyConversationPanelProps {
  bot: Pick<ChatBotView, 'displayName' | 'avatarUrl'> | null;
  friend: ConversationUserView | null;
  session: BotChatSessionView | null;
  messages: ChatMessage[];
  loading: boolean;
  error: string | null;
  hasMore: boolean;
  isLoadingMore: boolean;
  loadMoreError: string | null;
  onRetry: () => void;
  onLoadMore: () => void;
  onOpenSessionList?: () => void;
}

export function ReadOnlyConversationPanel({
  bot,
  friend,
  session,
  messages,
  loading,
  error,
  hasMore,
  isLoadingMore,
  loadMoreError,
  onRetry,
  onLoadMore,
  onOpenSessionList,
}: ReadOnlyConversationPanelProps) {
  const initiatorFor = useSessionInitiators(session ? [session.sessionId] : []);
  const initiator = session ? initiatorFor(session.sessionId) : undefined;
  const interactions = useMessageInteractions({
    sessionId: session?.sessionId,
    messages,
    isRequesting: false,
  });

  if (!bot || !session) {
    return (
      <section className="flex min-w-0 flex-1 items-center justify-center bg-background">
        <Empty
          title="请选择一个他人发起的会话"
          description="选择会话后，可在这里查看历史消息。"
          icon={<History className="h-5 w-5" />}
        />
      </section>
    );
  }

  if (error) {
    return (
      <section className="flex min-w-0 flex-1 items-center justify-center bg-background">
        <Empty
          title={error}
          description="历史消息暂时无法加载，请稍后重试。"
          icon={<History className="h-5 w-5" />}
          action={
            <Button variant="secondary" size="sm" onClick={onRetry}>
              重试
            </Button>
          }
        />
      </section>
    );
  }

  // 发起人身份未知（遗留问题：排查视角需明确告知）：会话 ID 无发起人证据段
  // （sessionInitiatorId 返回 null）时，此前回退好友名/「用户」会让排查者误以为身份已知
  // ——改为「身份未知」占位 + 头部提示条显性告知。与「profile 加载中」天然区分：
  // userId 已识别时 useSessionInitiators 先回退 {userId} 对象，不会走到未知分支。
  const initiatorUnknown = !initiator;
  const friendName = friend?.displayName?.trim();
  const friendMatches = !initiator || initiator.userId === friend?.userId;
  const senderName = initiatorUnknown
    ? '身份未知'
    : initiator?.displayName ||
      (friendMatches && friendName !== friend?.userId ? friendName : undefined) ||
      '用户';
  const target: ConversationTarget = {
    id: session.sessionId,
    name: initiator || initiatorUnknown ? bot.displayName : friend?.displayName ?? bot.displayName,
    avatar: senderName.charAt(0) || '人',
    engine: 'OpenClaw',
    status: 'available',
    summary: initiatorUnknown ? '历史对话（发起人身份未知）' : `与 ${senderName} 的历史对话`,
    kind: 'single',
  };

  // dmore 复测：消息区头像 24px 圆（与交互式面板 resolveSingleSender 一致）。
  const resolveSender = (message: ChatMessage) =>
    message.role === 'assistant'
      ? {
          name: bot.displayName,
          avatar: <Avatar name={bot.displayName} src={bot.avatarUrl} size={24} />,
        }
      : {
          name: senderName,
          avatar: <Avatar key={initiator?.avatarUrl ?? senderName} name={senderName} src={initiator?.avatarUrl} size={24} />,
        };

  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
      <ChatLayout className="min-h-0 flex-1">
        <ChatPanelHeader
        target={target}
        sessionTitle={session.title}
        sessionCode={session.sessionId}
        onOpenSessionList={onOpenSessionList}
      />
        {initiatorUnknown ? (
          /* 发起人身份不可识别提示条（遗留问题：排查视角需明确告知）：历史消息接口不带
             发言者身份，用户侧消息一律按「发起人」归属，不代表实际发言者。 */
          <div className="flex shrink-0 items-center gap-2 border-b border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            <Info className="size-3.5 shrink-0" aria-hidden />
            <span>无法识别该会话的发起人身份：历史消息仅按角色展示，用户侧消息不代表实际发言者。</span>
          </div>
        ) : null}
        {loadMoreError ? (
          <div className="flex items-center justify-center gap-2 border-b border-destructive/20 bg-destructive/5 px-3 py-2 text-xs text-destructive">
            <span>{loadMoreError}</span>
            <Button variant="ghost" size="sm" className="h-7 text-destructive" onClick={onLoadMore}>
              重试
            </Button>
          </div>
        ) : null}
        <ChatMessageList
          messages={messages}
          isRequesting={false}
          isLoadingMessages={loading}
          interactions={interactions}
          onStop={() => {}}
          onEditMessage={() => {}}
          onQuoteSelected={() => {}}
          onExplainSelected={() => {}}
          resolveSender={resolveSender}
          getMessageTime={getMessageTime}
          getMessageBlocks={getMessageBlocks}
          hasMoreHistory={hasMore}
          isLoadingMoreHistory={isLoadingMore}
          onLoadMoreHistory={onLoadMore}
          readOnly
          emptyPlaceholder="暂无历史消息"
        />
      </ChatLayout>
    </section>
  );
}
