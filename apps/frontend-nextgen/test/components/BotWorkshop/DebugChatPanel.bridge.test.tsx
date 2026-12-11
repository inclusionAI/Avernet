/** @jest-environment jsdom */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotSessionFileUpload } from '@/pages/Workspace/hooks/useBotSessionFileUpload';
import { useBotCapabilitySets } from '@/pages/Workspace/hooks/useBotCapabilitySets';
import { botSessionService } from '@/services/workspace/botSessionService';
import { clearBotModelCache } from '@/services/workspace/botModelCache';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import '@testing-library/jest-dom';
import { render, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';

jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotCapabilitySets');
jest.mock('@/pages/Workspace/hooks/useBotSessionFileUpload');
jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), listModels: jest.fn(), createSession: jest.fn() },
}));
jest.mock('@/components/Workspace/TaskEscortPanel', () => ({
  TaskEscortPanel: () => null,
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: () => <div data-testid="composer" />,
}));
jest.mock('@/components/ui/Select', () => ({
  Select: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: () => null,
  SelectItem: () => null,
}));

const bot = {
  id: 'default', name: 'Default Bot', ownerId: '197262',
  lifecycle: 'running', serviceMode: 'non-service',
} as BotDomain;
const sessions = jest.mocked(botSessionService.listSessions);
const models = jest.mocked(botSessionService.listModels);
const chat = jest.mocked(useBotChat);
const onRequest = jest.fn();
const botChatRequest = {
  chat: { messages: [], isRequesting: false, onRequest, abort: jest.fn() },
  connectionStatus: 'disconnected',
  send: jest.fn(),
  stop: jest.fn(),
} as unknown as ReturnType<typeof useBotChat>;

beforeEach(() => {
  jest.mocked(useBotSessionFileUpload).mockReturnValue({ tasks: [], isUploading: false,
    stageFiles: jest.fn(), submit: jest.fn(), removeTask: jest.fn(), cancelAll: jest.fn(),
  });
  clearBotModelCache();
  jest.clearAllMocks();
  sessions.mockResolvedValue({ ok: true, data: [{
    sessionId: 's1', botId: 'default', title: 'Debug', messageCount: 0, gmtCreate: '', gmtModified: '',
  }] });
  models.mockResolvedValue({ ok: true, data: [] });
  chat.mockReturnValue(botChatRequest);
  jest.mocked(useBotCapabilitySets).mockReturnValue(null);
});

afterEach(() => useWorkspaceStore.setState({ activeIdentityId: null }));

it('window.aixBridge.submit 定向当前调试会话（buildRequestParams 镜像 chat.onRequest 口径）', async () => {
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(sessions).toHaveBeenCalled());
  window.aixBridge?.submit('hello');
  await waitFor(() => expect(onRequest).toHaveBeenCalledWith(expect.objectContaining({
    content: 'hello',
    sessionId: 's1',
    userMessage: { content: 'hello', extra: { displayTime: expect.any(String) } },
  })));
});

it('卸载后 submit 不再命中调试 handler（卡片离开调试页不再劫持）', async () => {
  const { unmount } = render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(sessions).toHaveBeenCalled());
  unmount();
  const callsAtUnmount = onRequest.mock.calls.length;
  window.aixBridge?.submit('after-unmount');
  expect(onRequest.mock.calls.length).toBe(callsAtUnmount);
});

it('卡片 execute 动作 extra 不进请求参数（__taskAction/task 天然剥除）', async () => {
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(sessions).toHaveBeenCalled());
  window.aixBridge?.submit('plain-text', { someCardExtra: 1 });
  await waitFor(() => expect(onRequest).toHaveBeenCalledWith(expect.objectContaining({
    content: 'plain-text',
    sessionId: 's1',
  })));
  expect(JSON.stringify(onRequest.mock.calls.at(-1))).not.toContain('someCardExtra');
});
