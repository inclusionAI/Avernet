/** @jest-environment jsdom */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { CallerModeBanner } from '@/pages/Workspace/Chat/components/CallerModeBanner';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { useCallerRuntimePreparingStore } from '@/stores/callerRuntimePreparingStore';

jest.mock('@/services/backendApi/bots/botController', () => ({
  getCallerInstanceStatus: jest.fn(async () => ({ data: { exists: true, alive: false } })),
}));

const callerBot: ChatBotView = {
  botId: 'b:1',
  realBotId: 'b',
  ownerId: '1',
  displayName: 'Caller Bot',
  online: true,
  chatable: true,
  botType: 'service',
  callType: 'caller',
};

beforeEach(() => {
  useCallerRuntimePreparingStore.setState({ byBotId: {} });
});

it('caller bot 常驻展示 Caller 模式说明', () => {
  render(<CallerModeBanner bot={callerBot} userId="901" />);
  expect(screen.getByTestId('caller-mode-banner')).toHaveAttribute('data-state', 'idle');
  expect(screen.getByText('Caller 模式')).toBeInTheDocument();
  expect(screen.getByText(/会话仅对你可见/)).toBeInTheDocument();
});

it('首次会话等待专属实例时展示原因、等待时长与进度条', async () => {
  useCallerRuntimePreparingStore.getState().start(callerBot.botId);
  render(<CallerModeBanner bot={callerBot} userId="901" />);
  expect(screen.getByTestId('caller-mode-banner')).toHaveAttribute('data-state', 'preparing');
  expect(screen.getByText('正在准备你的专属运行环境')).toBeInTheDocument();
  expect(screen.getByRole('progressbar')).toBeInTheDocument();
  await waitFor(() => expect(screen.getByText(/专属实例已分配|正在为你准备专属实例/)).toBeInTheDocument());
});

it('部署失败时展示明确错误并提供重试入口', () => {
  useCallerRuntimePreparingStore.getState().start(callerBot.botId);
  useCallerRuntimePreparingStore.getState().fail(callerBot.botId, '实例部署失败，请稍后重试');
  const onRetry = jest.fn();
  render(<CallerModeBanner bot={callerBot} userId="901" onRetry={onRetry} />);
  expect(screen.getByText('专属实例准备失败')).toBeInTheDocument();
  expect(screen.getByText('实例部署失败，请稍后重试')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it('owner bot 不渲染 Caller 引导条', () => {
  const { container } = render(<CallerModeBanner bot={{ ...callerBot, callType: 'owner' }} userId="901" />);
  expect(container).toBeEmptyDOMElement();
});
