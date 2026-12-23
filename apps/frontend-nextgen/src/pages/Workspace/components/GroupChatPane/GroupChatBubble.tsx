import { Badge } from '@/components/ui';
import { codeBlockPlugin } from '@/components/Workspace/CodeBlock';
import { ThinkingRow, ToolStepsBlock, toolStepsPlugin } from '@/components/Workspace/ToolSteps';
import { MessageCopyAction, MessageInteractionToolbar } from '@/components/Workspace/MessageInteractionToolbar';
import { MessageSenderLayout, MessageSenderMeta } from '@/components/Workspace/MessageSenderMeta';
import type { GroupView, ParticipantSummaryView, ParticipantView } from '@/domain/collaboration';
import { isSameHumanIdentity } from '@/domain/userIdentity';
import { getMessageText } from '@/pages/Workspace/hooks/useMessageInteractions';
import type { ChatMessage } from '@tc-chat/core';
import { Bubble } from '@tc-chat/ui/es/Bubble';
import { aixUiPlugin, fileRefPlugin } from '@tc-chat/ui/es/MarkdownRender';
import { GroupChatRunStatus } from './GroupChatRunStatus';
import { getMessageBlocks, getMessageTime, isStreamingAssistantMessage, resolveSender } from './messageHelpers';
import { ReplyProgressIndicator } from './ReplyProgressIndicator';
import { SystemMessageItem } from './SystemMessageItem';

export interface GroupChatBubbleProps {
  message: ChatMessage;
  isLastMessage: boolean;
  isRequesting: boolean;
  group: GroupView;
  participants: ParticipantView[];
  /** 会话展示成员摘要；缺省时回退完整 participants。头像解析优先生效。 */
  displayParticipants?: ParticipantSummaryView[];
  sessionId?: string;
  /** 顶栏当前登录用户头像；用户消息优先复用此头像。 */
  userAvatarUrl?: string;
  /** 当前认证 human 身份 ID，用于区分其他 human 成员。 */
  userIdentityId?: string | null;
  /** 当前认证 human 名称；仅在 userIdentityId 匹配消息 sender 时使用。 */
  userIdentityName?: string | null;
  onCopy?: (text: string) => void | boolean | Promise<void | boolean>;
  onEdit?: () => void;
  isEditable?: boolean;
  onStop?: () => void;
  onQuote?: () => void;
  onExplain?: () => void;
}

export function GroupChatBubble({
  message,
  isLastMessage,
  isRequesting,
  group,
  participants,
  displayParticipants,
  sessionId,
  userAvatarUrl,
  userIdentityId,
  userIdentityName,
  onCopy,
  onEdit,
  isEditable,
  onStop,
  onQuote,
  onExplain,
}: GroupChatBubbleProps) {
  if (message.role === 'system') {
    return <SystemMessageItem message={message} />;
  }
  const sender = resolveSender(
    message, group, displayParticipants ?? participants, userAvatarUrl, userIdentityId, userIdentityName,
  );
  const senderId = typeof message.extra?.senderId === 'string' ? message.extra.senderId : undefined;
  // user 仅代表 human 消息；必须匹配当前登录用户，不能把其他群成员也排到右侧。
  const isCurrentUser = message.role === 'user' && isSameHumanIdentity(senderId, userIdentityId, 'human');
  const align = isCurrentUser ? 'right' : 'left';
  const messageText = getMessageText(message);
  // 多 Bot 并发输出时每条流式消息各自展示「…」/光标：streaming 态按消息自身 status 判定，
  // 不再用 isLastMessage 当代理（旧实现只认最后一条，并发中的其他 Bot 气泡不显示动画）。
  // isLastMessage && isRequesting 兜底仅认 pending 占位间隙，终态消息不得按流式渲染（见 helper 注释）。
  const isStreamingMessage = isStreamingAssistantMessage(message, isLastMessage, isRequesting);
  const messageActionsProps = {
    onCopy: () => onCopy?.(messageText),
    onEdit,
    isEditable: message.role === 'user' && isEditable && Boolean(messageText.trim()),
    isStreaming: isLastMessage && message.role === 'assistant' && (isRequesting || message.status === 'streaming'),
    onStop,
  };
  const messageActions = <MessageInteractionToolbar showCopy={false} {...messageActionsProps} />;

  return (
    <>
      <div className="group relative">
        <MessageSenderLayout
          avatar={sender?.avatar}
          align={align}
          meta={
            <div className={`flex min-w-0 items-center gap-1.5 ${isCurrentUser ? 'justify-end' : ''}`}>
              <MessageSenderMeta
                name={sender?.name ?? (message.role === 'user' ? '未命名成员' : '未命名 Bot')}
                nameBadge={!isCurrentUser && (message.role === 'user' || message.role === 'assistant') ? (
                  <Badge tone="primary" className="shrink-0">{message.role === 'assistant' ? 'Bot' : '用户'}</Badge>
                ) : undefined}
                time={getMessageTime(message)}
                align={align}
              />
              {isStreamingMessage ? <ReplyProgressIndicator /> : null}
            </div>
          }
        >
          <Bubble
            className="message-bubble-compact [--aix-markdown-font-size:14px] [--aix-font-size-base:14px]"
            sender={{
              role: message.role,
              align,
              name: undefined,
              // dmore 用户气泡口径：与 chat 页一致（#F5F5F5 灰底 rx12，替代 v1 的 primary/0.1）。
              bubbleColor: message.role === 'user' ? 'hsl(var(--muted))' : undefined,
              maxWidth: '48rem',
            }}
            timestamp={undefined}
            blocks={getMessageBlocks(message, sessionId)}
            preset="openclaw"
            markdown={{ preset: 'full', extensions: [aixUiPlugin, fileRefPlugin, codeBlockPlugin, toolStepsPlugin] }}
            renderers={{ thinking: ThinkingRow, tool_execution: ToolStepsBlock }}
            isStreaming={isStreamingMessage}
            actions={message.role === 'assistant' ? messageActions : undefined}
          />
        </MessageSenderLayout>
        {onCopy || onQuote || onExplain || (message.role === 'user' && isEditable && onEdit) ? (
          <MessageCopyAction
            testId={`message-copy-action-${message.id}`}
            align={align}
            onCopy={() => onCopy?.(messageText)}
            onEdit={onEdit}
            isEditable={message.role === 'user' && isEditable && Boolean(messageText.trim())}
            onQuote={onQuote}
            onExplain={onExplain}
          />
        ) : null}
      </div>
      <GroupChatRunStatus message={message} participants={participants} />
    </>
  );
}

/**
 * 等待 Bot 回复的「思考中」省略号气泡。
 *
 * 群聊中哪个 Bot 会回复要等 ws 消息到达才能确定，等待期无法预知回复者，
 * 因此只保留动态省略号与占位头像，不展示具体名称——
 * 否则会先显示某个猜测 Bot(如 Bot A)的名称,真实回复(如 Bot B)到达后
 * 名称突变成正确 Bot，产生闪烁(Bot A → Bot B)。真实回复消息由
 * GroupChatBubble 经 resolveSender 解析出正确 Bot 名称后接管。
 */
export function ThinkingBubble({ label }: { label?: string }) {
  return (
    <Bubble
      className="message-bubble-compact [--aix-markdown-font-size:14px] [--aix-font-size-base:14px]"
      sender={{
        role: 'assistant',
        align: 'left',
        maxWidth: '48rem',
        avatar: <span className="h-8 w-8 shrink-0" aria-hidden="true" />,
      }}
      blocks={[{ type: 'text', content: label ?? '' }] as never}
      preset="openclaw"
      markdown="full"
      isStreaming
    />
  );
}
