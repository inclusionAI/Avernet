/** @jest-environment jsdom */
import type { DeliveryStatusView, GroupView, IdentityView, ParticipantMode, SessionView } from '@/domain/collaboration';
import { GroupChatCollabPanel } from '@/pages/Workspace/components/GroupChatPane/GroupChatCollabPanel';
import { useCollabPanel } from '@/pages/Workspace/hooks/useCollabPanel';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

jest.mock('@/stores/workspaceStore', () => {
  const store = { identities: [], setActiveIdentity: () => undefined };
  return { useWorkspaceStore: (select: (state: typeof store) => unknown) => select(store) };
});
jest.mock('@/pages/Workspace/components/GroupChatPane/ManagerWorkerTasks', () => ({ ManagerWorkerTasks: () => null }));

Element.prototype.scrollIntoView ??= () => undefined;
Element.prototype.hasPointerCapture ??= () => false;

const queued: DeliveryStatusView = {
  delivery_id: 'delivery', message_id: 'message', target_bot_id: 'bot-a',
  flow_kind: 'group', kind: 'send', status: 'queued', state_version: 1,
  run_id: null, wait_reason: 'prior_message_running', admission_error: null, content_preview: '队列中的问题',
};
const human: IdentityView = { id: 'human_1', kind: 'user', displayName: '用户', online: true };

function Panel({ mode, historyOnly = false, empty = false, manager = false, identity = human }: {
  mode: ParticipantMode;
  historyOnly?: boolean;
  empty?: boolean;
  manager?: boolean;
  identity?: IdentityView;
}) {
  const session: SessionView = {
    sessionId: 'session', groupId: 'group', title: '会话', status: 'running', kind: 'chat',
    createdAt: 1, lastMessageAt: 1, favorite: false,
    participants: [
      { actorId: 'human_1', kind: 'human', name: '用户', mode, role: 'member' },
      { actorId: 'bot-a', kind: 'bot', name: '甲', mode: 'auto', role: manager ? 'manager' : 'member' },
    ],
  };
  const panel = useCollabPanel(session, identity, async () => true, '1');
  return (
    <GroupChatCollabPanel
      panel={panel}
      session={session}
      group={{ kind: manager ? 'task_master_slave' : 'free_chat' } as GroupView}
      messages={[]}
      historyOnly={historyOnly}
      abortingBotIds={new Set()}
      abortBot={async () => {}}
      onCancelDelivery={async () => {}}
      queuedDeliveries={empty ? [] : [queued]}
      processingDeliveries={empty ? [] : [{ ...queued, status: 'running', delivery_id: 'running', message_id: 'prior' }]}
    />
  );
}

describe('Human 视角的处理列表', () => {
  it.each(['present', 'auto', 'muted'] as const)('%s 仍显示排队详情和已有操作', async (mode) => {
    render(<Panel mode={mode} />);
    expect(screen.getByRole('status')).toHaveTextContent('1 个 Bot 处理中 · 1 项待处理');
    fireEvent.click(screen.getByRole('button', { name: '查看处理列表' }));
    expect(await screen.findByText('队列中的问题')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /取消发往 甲/ })).toBeInTheDocument();
  });

  it('未加入仍有加入入口，只读快照不能取消或停止', async () => {
    render(<Panel mode="absent" />);
    expect(screen.getByRole('button', { name: '加入当前会话' })).toBeInTheDocument();
    expect(screen.getByText(/上次加载时.*1 项待处理/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '查看处理列表' }));
    expect(await screen.findByText('队列中的问题')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /停止|取消/ })).not.toBeInTheDocument();
  });

  it('Manager 会话的历史只读视角同样隐藏操作', async () => {
    render(<Panel mode="present" manager historyOnly />);
    expect(screen.getByText(/上次加载时.*Manager 处理中/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '待处理 1 条' }));
    expect(await screen.findByText('队列中的问题')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /停止|取消/ })).not.toBeInTheDocument();
  });

  it('空队列不占用处理栏，Bot 视角保留身份控制', () => {
    const { rerender } = render(<Panel mode="auto" empty />);
    expect(screen.queryByLabelText('群聊处理状态')).not.toBeInTheDocument();
    rerender(<Panel mode="present" identity={{ ...human, id: 'bot-a', kind: 'bot' }} />);
    expect(screen.queryByLabelText('群聊处理状态')).not.toBeInTheDocument();
    expect(screen.getByText('Bot控制')).toBeInTheDocument();
  });
});
