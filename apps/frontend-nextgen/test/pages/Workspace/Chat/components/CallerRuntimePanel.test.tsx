/** @jest-environment jsdom */
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ConversationBotItem } from '@/pages/Workspace/Chat/components/ConversationBotItem';
import type { CallerRuntimeState } from '@/pages/Workspace/Chat/hooks/useCallerConversationRuntime';
import { CallerRuntimePanel } from '@/pages/Workspace/Chat/components/CallerRuntimePanel';

jest.mock('@/components/Workspace/ChatPanel/ChatMessageList', () => ({
  ChatMessageList: ({ messages, readOnly }: { messages: Array<{ content: string }>; readOnly: boolean }) => (
    <div data-testid="cached-history" data-readonly={readOnly}>{messages.map((message) => message.content).join('')}</div>
  ),
}));
jest.mock('@tc-chat/ui/es/ChatLayout', () => ({
  ChatLayout: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));

it('requires confirmation before recovering the current user runtime', () => {
  const restart = jest.fn();
  render(<CallerRuntimePanel state="abnormal" onRestart={restart} onOpenSessionList={() => undefined} />);
  fireEvent.click(screen.getByRole('button', { name: '重启对话服务' }));
  expect(restart).not.toHaveBeenCalled();
  expect(screen.getByText(/仅重启面向你的对话服务/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '确认重启' }));
  expect(restart).toHaveBeenCalledTimes(1);
});

it('shows preparation guidance without an enabled recovery action', () => {
  render(<CallerRuntimePanel state="preparing" onRestart={jest.fn()} onOpenSessionList={() => undefined} />);
  expect(screen.getByText(/正在为你准备专属对话服务/)).toBeInTheDocument();
  expect(screen.getByText(/稍后回来继续/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重启对话服务' })).not.toBeInTheDocument();
});

function renderCallerRow(state: CallerRuntimeState, lifecycle = 'ACTIVE') {
  const onToggle = jest.fn();
  const noop = () => undefined;
  render(<ConversationBotItem
    bot={{ botId: 'bot', realBotId: 'bot', displayName: '测试 Bot', chatable: true, online: true,
      callType: 'caller', engine: 'openclaw', botType: 'service', status: lifecycle }}
    section="managed" expanded selectedSessionId={null} origin="mine" scope="all" sessionKey=""
    callerRuntimeState={state} onToggle={onToggle} onOriginChange={noop} onScopeChange={noop}
    onSearchSession={noop} onCreateSession={noop} onSelectSession={noop} onLoadMore={noop}
    isFavoritePending={() => false}
  />);
  return onToggle;
}

it('displays the Caller badge and warning while keeping the Bot row reachable', () => {
  const onToggle = renderCallerRow('abnormal');
  expect(screen.getByText('Caller 模式')).toBeInTheDocument();
  expect(screen.getByLabelText('该 Bot 的对话服务异常，重启后可恢复')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '新建会话' })).not.toBeInTheDocument();
  expect(screen.getByLabelText('会话列表：测试 Bot')).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
  expect(onToggle).toHaveBeenCalled();
});

it('keeps unavailable lifecycle presentation ahead of Caller warning', () => {
  renderCallerRow('abnormal', 'RECYCLED');
  expect(screen.queryByLabelText('该 Bot 的对话服务异常，重启后可恢复')).not.toBeInTheDocument();
});

it('retains previously loaded history in a disabled view during recovery', () => {
  render(<CallerRuntimePanel state="restarting" onRestart={jest.fn()} onOpenSessionList={() => undefined}
    history={{
      sessionId: 'session', botName: 'Bot', userName: 'Human', userId: 'human',
      messages: [{ id: 'message', role: 'assistant', content: '历史内容', status: 'history' }],
    }} />);
  const history = screen.getByTestId('cached-history');
  expect(history).toHaveTextContent('历史内容');
  expect(history).toHaveAttribute('data-readonly', 'true');
  expect(history.closest('[aria-disabled="true"]')).toHaveClass('pointer-events-none', 'opacity-50');
});
