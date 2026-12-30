/** @jest-environment jsdom */
import { defaultCapabilities, extendCapabilities } from '@/capabilities';
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { botSessionService } from '@/services/workspace/botSessionService';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import '@testing-library/jest-dom';
import { render, screen, waitFor } from '@testing-library/react';

jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), listModels: jest.fn(), createSession: jest.fn() },
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: () => <div data-testid="composer" />,
}));
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({
  useBotModels: () => ({ models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() }),
}));

const bot = {
  id: 'default', name: 'Default Bot', ownerId: '197262',
  lifecycle: 'running', serviceMode: 'non-service',
} as BotDomain;
const sessions = jest.mocked(botSessionService.listSessions);
const models = jest.mocked(botSessionService.listModels);

beforeEach(() => {
  jest.clearAllMocks();
  sessions.mockResolvedValue({
    ok: true,
    data: [{ sessionId: 's1', botId: 'default', title: '调试', messageCount: 1, gmtModified: '', gmtCreate: '' }],
  });
  models.mockResolvedValue({ ok: true, data: [] });
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages: [{ id: 'm1', role: 'user', content: '你好调试' }], isRequesting: false },
    connectionStatus: 'connected',
    historyReady: true,
    send: jest.fn(), stop: jest.fn(),
  } as unknown as ReturnType<typeof useBotChat>);
});

afterEach(() => useWorkspaceStore.setState({ activeIdentityId: null }));

test('自身消息右置:整行 justify-end,内容列在前、头像殿后', async () => {
  render(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      onClose={jest.fn()}
      onToggleFullscreen={jest.fn()}
    />,
  );
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  const row = screen.getByText('你好调试').closest('div.group')!;
  expect(row).not.toBeNull();
  // 右置行:justify-end;头像殿后(内容列在前)
  expect(row.className).toContain('justify-end');
  const bubbles = row.querySelector('.bg-muted');
  expect(bubbles).not.toBeNull();
  const lastChild = row.lastElementChild!;
  expect(lastChild.className).toContain('bg-brand/15');

  // 内容列在前(含正文)、头像殿后
  expect(row.firstElementChild).toContainHTML('你好调试');
  expect(row.lastElementChild!.className).toContain('bg-brand/15');
});

test('调试用户消息调用部署侧展示投影，保留原消息供聊天使用', async () => {
  const present = jest.fn(() => ({ content: '用户问题', header: <span>只读引用卡片</span> }));
  extendCapabilities({ getUserMessagePresentation: () => ({ status: 'available', value: present }) });
  try {
    render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
    expect(await screen.findByText('只读引用卡片')).toBeVisible();
    expect(screen.getByText('用户问题')).toBeVisible();
    expect(present).toHaveBeenCalledWith('你好调试');
  } finally {
    extendCapabilities({ getUserMessagePresentation: defaultCapabilities.getUserMessagePresentation });
  }
});

test('历史装载在途时展示骨架屏,不闪空态', async () => {
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages: [], isRequesting: false },
    connectionStatus: 'connected',
    historyReady: false,
    send: jest.fn(), stop: jest.fn(),
  } as unknown as ReturnType<typeof useBotChat>);
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  // 主对话同款誊写中骨架,而非空白或空态文案
  const skeleton = await screen.findByRole('status');
  expect(skeleton).toHaveAttribute('aria-label', '加载调试会话消息');
  expect(screen.queryByText('还没有对话')).not.toBeInTheDocument();
});

test('选中会话无任何对话历史时展示发送消息空态', async () => {
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages: [], isRequesting: false },
    connectionStatus: 'connected',
    historyReady: true,
    send: jest.fn(), stop: jest.fn(),
  } as unknown as ReturnType<typeof useBotChat>);
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  await screen.findByText('还没有对话');
  expect(screen.getByText('在下方发送第一条消息，开始与 Bot 调试对话。')).toBeInTheDocument();
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});
