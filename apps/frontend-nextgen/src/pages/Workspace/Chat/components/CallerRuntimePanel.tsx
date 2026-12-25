import { Avatar, Button, ConfirmDialog, IconButton } from '@/components/ui';
import { AlertTriangle, CheckCircle2, List, Loader2 } from 'lucide-react';
import { useState } from 'react';
import type { ChatMessage } from '@tc-chat/core';
import { ChatLayout } from '@tc-chat/ui/es/ChatLayout';
import { ChatMessageList } from '@/components/Workspace/ChatPanel/ChatMessageList';
import { getMessageBlocks, getMessageTime } from '@/components/Workspace/ChatPanel/chatPanelPresentation';
import { useMessageInteractions } from '../../hooks/useMessageInteractions';
import type { CallerRuntimeState } from '../hooks/useCallerConversationRuntime';

interface CallerHistory {
  messages: ChatMessage[];
  sessionId: string;
  botName: string;
  botAvatar?: string;
  userName: string;
  userId: string;
}

function DisabledCallerHistory({ history }: { history: CallerHistory }) {
  const interactions = useMessageInteractions({ messages: history.messages, sessionId: history.sessionId, isRequesting: false });
  const noop = () => undefined;
  return (
    <div ref={(element) => { if (element) element.inert = true; }} aria-disabled="true"
      className="pointer-events-none flex min-h-0 flex-1 flex-col opacity-50">
      <ChatLayout className="min-h-0 flex-1">
      <ChatMessageList messages={history.messages} authenticatedUserId={history.userId}
        conversationKey={history.sessionId} isRequesting={false} isLoadingMessages={false}
        interactions={interactions} onStop={noop} onEditMessage={noop}
        onQuoteSelected={noop} onExplainSelected={noop} readOnly
        resolveSender={(message) => message.role === 'assistant'
          ? { name: history.botName, avatar: <Avatar name={history.botName} src={history.botAvatar} size={24} /> }
          : { name: history.userName, avatar: <Avatar name={history.userName} size={24} /> }}
        getMessageTime={getMessageTime} getMessageBlocks={getMessageBlocks} />
      </ChatLayout>
    </div>
  );
}

export function CallerRuntimePanel({ state, onRestart, onOpenSessionList, history }: {
  state: CallerRuntimeState;
  onRestart(): void;
  onOpenSessionList(): void;
  history?: CallerHistory;
}) {
  const [confirm, setConfirm] = useState(false);
  if (state === 'ready' || state === 'recovered') {
    return <div role="status" className="pointer-events-none absolute inset-x-4 top-2 z-20 flex items-center justify-center gap-2 rounded-md bg-success/10 p-3 text-sm text-success">
      <CheckCircle2 className="h-4 w-4" /> {state === 'recovered' ? '对话服务已恢复' : '对话服务已就绪，可以开始对话了'}
    </div>;
  }
  const abnormal = state === 'abnormal';
  const restarting = state === 'restarting';
  const creating = state === 'creating';
  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
      <div className="m-2 self-start lg:hidden">
        <IconButton label="打开会话列表" icon={<List className="h-4 w-4" />} onClick={onOpenSessionList} />
      </div>
      <div role="status" className={'mx-4 mt-4 flex items-center gap-3 rounded-lg border p-4 text-sm ' + (abnormal ? 'border-warning/30 bg-warning/10' : 'border-primary/20 bg-primary/5')}>
        {abnormal ? <AlertTriangle className="h-5 w-5 shrink-0 text-warning" /> : <Loader2 className="h-5 w-5 shrink-0 animate-spin text-primary" />}
        <div className="flex-1">
          <p className="font-medium">{abnormal ? '对话服务异常，需重启后使用' : restarting ? '对话服务重启中…预计 10–30 秒恢复' : creating ? '正在创建会话…' : '正在为你准备专属对话服务…首次准备约需几分钟'}</p>
          {!abnormal && <p className="mt-1 text-muted-foreground">你可以先去处理其他事务，稍后回来继续。</p>}
        </div>
        {abnormal && <Button onClick={() => setConfirm(true)}>重启对话服务</Button>}
      </div>
      {history?.messages.length ? <DisabledCallerHistory history={history} /> : (
        <div className="flex flex-1 items-center justify-center text-sm text-muted-foreground">对话服务就绪后即可继续会话</div>
      )}
      <div aria-disabled="true" className="m-4 rounded-xl border bg-muted/40 p-4 text-sm text-muted-foreground">对话输入暂不可用</div>
      <ConfirmDialog open={confirm} title="重启对话服务"
        description="仅重启面向你的对话服务，不影响其他用户。恢复将沿用现有实例及历史会话，预计约需 10–30 秒。"
        confirmText="确认重启" onCancel={() => setConfirm(false)}
        onConfirm={() => { setConfirm(false); onRestart(); }} />
    </section>
  );
}
