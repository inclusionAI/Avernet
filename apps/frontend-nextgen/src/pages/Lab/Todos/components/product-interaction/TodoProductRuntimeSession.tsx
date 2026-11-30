import type { TodoProductInteractionRuntimeSession } from '@/domain/todos/models';
import { Badge, Empty } from '@/components/ui';
import { Bot } from 'lucide-react';
import { formatInteractionTime, TODO_ASSISTANT_NAME } from './interactionConversation';

interface TodoProductRuntimeSessionProps {
  runtimeSession?: TodoProductInteractionRuntimeSession;
}

export function TodoProductRuntimeSession({ runtimeSession }: TodoProductRuntimeSessionProps) {
  const session = runtimeSession ?? {
    messages: [],
    bound: false,
    limit: 200,
  };
  const hasMessages = session.messages.length > 0;

  return (
    <section
      role="region"
      aria-label={`${TODO_ASSISTANT_NAME}会话`}
      className="overflow-hidden rounded-xl border-border bg-card shadow-none"
    >
      <div className="flex items-center gap-2 border-b border-divider px-3 py-2.5">
        <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
          <Bot className="size-3.5" aria-hidden />
        </span>
        <span className="text-sm font-medium text-foreground">{TODO_ASSISTANT_NAME}</span>
        <Badge className="border border-primary/20 bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">
          会话
        </Badge>
        {session.messagesComplete === false ? (
          <span className="ml-auto text-xs text-muted-foreground">
            仅展示最近 {session.limit} 条
          </span>
        ) : null}
      </div>
      {session.errorCode ? (
        <div className="px-3 py-6">
          <Empty
            title="会话内容暂不可用"
            description="待办助手会话读取失败，请稍后刷新。"
            compact
          />
        </div>
      ) : hasMessages ? (
        <ol className="m-0 list-none space-y-4 px-3 py-3">
          {session.messages.map((message) => (
            <li key={message.messageId} className="flex items-start gap-2">
              <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
                <Bot className="size-3.5" aria-hidden />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-sm font-medium text-foreground">{TODO_ASSISTANT_NAME}</span>
                  {message.createdAt ? (
                    <time className="text-xs text-muted-foreground/70">
                      {formatInteractionTime(message.createdAt)}
                    </time>
                  ) : null}
                </div>
                <p className="m-0 mt-1 whitespace-pre-wrap break-words text-sm leading-6 text-foreground/85">
                  {message.content || '（无文本内容）'}
                </p>
              </div>
            </li>
          ))}
        </ol>
      ) : (
        <div className="px-3 py-6">
          <Empty title="暂无会话内容" description="待办助手还没有生成消息。" compact />
        </div>
      )}
    </section>
  );
}
