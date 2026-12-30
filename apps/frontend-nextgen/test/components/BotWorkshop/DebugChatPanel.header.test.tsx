/** @jest-environment jsdom */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotSessionFilesFeature } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { botSessionService } from '@/services/workspace/botSessionService';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotSessionFilesFeature');
const mockOpenFileDrawer = jest.fn();
const mockCloseFileDrawer = jest.fn();
const mockCancelUploads = jest.fn();
const mockFileFeature = {
  filesSupported: true,
  fileDrawerOpen: false,
  openFileDrawer: mockOpenFileDrawer,
  closeFileDrawer: mockCloseFileDrawer,
  cancelUploads: mockCancelUploads,
  featureNode: <div data-testid="session-files-feature" />,
};
jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), listModels: jest.fn(), createSession: jest.fn(), deleteSession: jest.fn() },
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: () => <div data-testid="composer" />,
}));

// jsdom 未实现 Pointer Capture / scrollIntoView,补齐 Radix Select 打开下拉所需的最小 API。
Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.scrollIntoView ??= () => undefined;
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({
  useBotModels: () => ({ models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() }),
}));

const bot = {
  id: 'default', name: 'Default Bot', ownerId: '197262',
  lifecycle: 'running', serviceMode: 'non-service', runtime: { engine: 'openclaw' },
} as BotDomain;
const sessions = jest.mocked(botSessionService.listSessions);
const models = jest.mocked(botSessionService.listModels);
const debugSessions = [
  { sessionId: 'dingtalk:bot:g:cidABC/DEF==:user', botId: 'default', title: '钉钉会话', messageCount: 1, gmtModified: '', gmtCreate: '' },
  { sessionId: 'next', botId: 'default', title: '剩余会话', messageCount: 0, gmtModified: '', gmtCreate: '' },
];

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(useBotSessionFilesFeature).mockImplementation((target) => ({
    ...mockFileFeature,
    filesSupported: target?.engine !== 'teclaw' && target?.botType !== 'desktop',
    featureNode: target?.engine === 'teclaw' || target?.botType === 'desktop' ? null : mockFileFeature.featureNode,
  } as unknown as ReturnType<typeof useBotSessionFilesFeature>));
  sessions.mockResolvedValue({ ok: true, data: [] });
  models.mockResolvedValue({ ok: true, data: [] });
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages: [], isRequesting: false }, connectionStatus: 'disconnected',
    send: jest.fn(), stop: jest.fn(),
  } as unknown as ReturnType<typeof useBotChat>);
});

afterEach(() => useWorkspaceStore.setState({ activeIdentityId: null }));

test('调试对话标题区:divider 下边框、无 Human-to-Agent 副标题', async () => {
  render(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      onClose={jest.fn()}
      onToggleFullscreen={jest.fn()}
    />,
  );
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  // 标题区行:56px 定高、描 --divider 下边框(取直圆角后与下方内容以 1px 分割线分界,借助关闭按钮定位所在行)
  const header = screen.getByLabelText('关闭调试对话').closest('div.h-14')!;
  expect(header).not.toBeNull();
  expect(header.className).toContain('border-b');
  expect(header.className).toContain('border-divider');

  // 副标题已删除
  expect(screen.queryByText(/Human-to-Agent/)).not.toBeInTheDocument();
  expect(screen.queryByText(/草稿环境|线上环境/)).not.toBeInTheDocument();
});

test('工具栏顺序:历史会话在右侧按钮组左边,操作按钮统一靠右(新建会话 → 刷新 → 资源管理 → 全屏 → 删除会话 → 任务护航 → 关闭)', async () => {
  sessions.mockResolvedValue({ ok: true, data: debugSessions });
  render(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      onClose={jest.fn()}
      onToggleFullscreen={jest.fn()}
    />,
  );
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  const labels = ['历史会话', '新建会话', '刷新调试会话', '资源管理', '全屏调试对话窗口', '删除当前会话', '任务护航', '关闭调试对话'];
  const nodes = labels.map((label) => screen.getByLabelText(label));
  for (let index = 0; index < nodes.length - 1; index += 1) {
    expect(
      nodes[index].compareDocumentPosition(nodes[index + 1]) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  }

  // 会话选择框被 flex-1 标题占位推向行末右侧,且位于首个操作按钮的左边
  expect(screen.getByLabelText('历史会话').previousElementSibling?.className).toContain('flex-1');

  // 关闭按钮左侧是短分割线(1px 宽的竖条)
  const close = screen.getByLabelText('关闭调试对话');
  const divider = close.previousElementSibling;
  expect(divider?.className).toContain('w-px');
  expect(divider?.className).toContain('h-5');
});

test('会话列表为空时下拉展示空状态指引', async () => {
  sessions.mockResolvedValue({ ok: true, data: [] });
  models.mockResolvedValue({ ok: true, data: [] });
  render(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      onClose={jest.fn()}
      onToggleFullscreen={jest.fn()}
    />,
  );
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  // jsdom 未实现 Pointer Capture,补齐 Radix Select 打开所需的最小 API
  fireEvent.keyDown(screen.getByRole('combobox', { name: '历史会话' }), { key: 'ArrowDown' });
  const listbox = await screen.findByRole('listbox');
  expect(listbox).toHaveTextContent('暂无调试会话,点击右侧「新建会话」开始调试');
  expect(screen.queryByRole('option')).not.toBeInTheDocument();
});

test('支持会话文件的引擎在选中会话后可从右上角打开会话资源', async () => {
  sessions.mockResolvedValue({ ok: true, data: debugSessions });
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" runtimeStage="draft" />);
  const trigger = await screen.findByRole('button', { name: '资源管理' });
  expect(screen.getByTestId('session-files-feature')).toBeInTheDocument();
  fireEvent.click(trigger);
  expect(mockOpenFileDrawer).toHaveBeenCalledTimes(1);
  expect(useBotSessionFilesFeature).toHaveBeenLastCalledWith(
    expect.objectContaining({ engine: 'openclaw', runtimeStage: 'draft' }),
    expect.objectContaining({ sessionId: debugSessions[0].sessionId }),
    '197262',
    expect.any(Function),
    undefined,
    // 调试抽屉不露「Bot 资源目录」Tab（对话栏目的 Tab 不受影响）。
    { subjectScoped: false, botResourceTab: false },
  );
});

test('TeClaw、桌面 Bot 与正式运行只读调试不展示会话资源入口', async () => {
  sessions.mockResolvedValue({ ok: true, data: debugSessions });
  const view = render(
    <DebugChatPanel
      bot={{ ...bot, runtime: { ...bot.runtime, engine: 'teclaw' } }}
      authenticatedUserId="197262"
      runtimeStage="draft"
    />,
  );
  await waitFor(() => expect(sessions).toHaveBeenCalled());
  expect(screen.queryByRole('button', { name: '资源管理' })).not.toBeInTheDocument();

  view.rerender(
    <DebugChatPanel bot={{ ...bot, deployment: 'local' }} authenticatedUserId="197262" runtimeStage="draft" />,
  );
  await waitFor(() => expect(useBotSessionFilesFeature).toHaveBeenLastCalledWith(
    expect.objectContaining({ botType: 'desktop' }),
    expect.any(Object),
    '197262',
    expect.any(Function),
    undefined,
    { subjectScoped: false, botResourceTab: false },
  ));
  expect(screen.queryByRole('button', { name: '资源管理' })).not.toBeInTheDocument();

  view.rerender(
    <DebugChatPanel bot={bot} authenticatedUserId="197262" runtimeStage="online" composerDisabled />,
  );
  await waitFor(() => expect(screen.getByLabelText('历史会话')).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: '资源管理' })).not.toBeInTheDocument();
});

test('任务护航入口与主对话共用盾牌图标和抽屉关联', async () => {
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(sessions).toHaveBeenCalled());

  const trigger = screen.getByRole('button', { name: '任务护航' });
  expect(trigger.querySelector('svg.lucide-shield-check')).toBeInTheDocument();
  expect(trigger).toHaveAttribute('aria-pressed', 'false');
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveAttribute('aria-controls', 'task-escort-panel');
  expect(trigger).toHaveAttribute('data-task-escort-trigger');
});

async function openDeleteDialog(items = debugSessions) {
  sessions.mockResolvedValue({ ok: true, data: items });
  render(<DebugChatPanel bot={{ ...bot, serviceMode: 'service' }} authenticatedUserId="collaborator" runtimeStage="draft" />);
  await waitFor(() => expect(screen.getByLabelText('删除当前会话')).toBeEnabled());
  fireEvent.click(screen.getByLabelText('删除当前会话'));
  await screen.findByRole('alertdialog');
}

test('删除确认蒙层打开期间 tooltip 不悬在蒙层上', async () => {
  jest.mocked(botSessionService.deleteSession).mockResolvedValue({ ok: true, data: null });
  sessions.mockResolvedValue({ ok: true, data: debugSessions });
  render(<DebugChatPanel bot={{ ...bot, serviceMode: 'service' }} authenticatedUserId="collaborator" runtimeStage="draft" />);
  await waitFor(() => expect(screen.getByLabelText('删除当前会话')).toBeEnabled());
  const trigger = screen.getByLabelText('删除当前会话');

  // 聚焦弹出「删除当前会话」tooltip(蒙层外的正常行为)
  fireEvent.focus(trigger);
  await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent('删除当前会话'));

  // 点击打开确认浮层:蒙层给 body 落 pointer-events:none,trigger 收不到 pointerleave,
  // 受控开关须强制收起气泡,不能留在蒙层上
  fireEvent.click(trigger);
  await screen.findByRole('alertdialog');
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
});

test('调试删除先确认，取消不提交', async () => {
  await openDeleteDialog();
  expect(botSessionService.deleteSession).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(botSessionService.deleteSession).not.toHaveBeenCalled();
  expect(screen.getByLabelText('历史会话')).toHaveTextContent('钉钉会话');
});

test('协作者删除成功保留 Owner/draft 调试范围并选中剩余会话', async () => {
  jest.mocked(botSessionService.deleteSession).mockResolvedValue({ ok: true, data: null });
  await openDeleteDialog();
  fireEvent.click(screen.getByRole('button', { name: /^删除$/ }));
  await waitFor(() => expect(screen.getByLabelText('历史会话')).toHaveTextContent('剩余会话'));
  expect(botSessionService.deleteSession).toHaveBeenCalledWith(
    expect.objectContaining({ ownerId: '197262', runtimeStage: 'draft' }),
    'collaborator', debugSessions[0].sessionId, false,
  );
});

test('删除失败保留当前会话和确认窗口', async () => {
  jest.mocked(botSessionService.deleteSession).mockResolvedValue({ ok: false, error: { code: 'FAILED', friendlyMessage: '删除失败', canRetry: true } });
  await openDeleteDialog();
  fireEvent.click(screen.getByRole('button', { name: /^删除$/ }));
  await waitFor(() => expect(botSessionService.deleteSession).toHaveBeenCalledTimes(1));
  expect(screen.getByLabelText('历史会话')).toHaveTextContent('钉钉会话');
  expect(screen.getByRole('alertdialog')).toBeInTheDocument();
});

test('最后一个会话删除后清空选中并禁用删除按钮', async () => {
  jest.mocked(botSessionService.deleteSession).mockResolvedValue({ ok: true, data: null });
  await openDeleteDialog([debugSessions[0]]);
  fireEvent.click(screen.getByRole('button', { name: /^删除$/ }));
  await waitFor(() => expect(screen.getByLabelText('删除当前会话')).toBeDisabled());
  expect(screen.getByLabelText('历史会话')).not.toHaveTextContent('钉钉会话');
});


test('删除请求防重入，切换 Bot 后旧请求不会改写新会话列表', async () => {
  let finish!: (value: { ok: true; data: null }) => void;
  jest.mocked(botSessionService.deleteSession).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  sessions.mockResolvedValue({ ok: true, data: debugSessions });
  const view = render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(screen.getByLabelText('删除当前会话')).toBeEnabled());
  fireEvent.click(screen.getByLabelText('删除当前会话'));
  const confirm = await screen.findByRole('button', { name: /^删除$/ });
  fireEvent.click(confirm);
  expect(confirm).toBeDisabled();
  fireEvent.click(confirm);
  expect(botSessionService.deleteSession).toHaveBeenCalledTimes(1);
  const next = { ...debugSessions[1], botId: 'different', title: '新 Bot 会话' };
  sessions.mockResolvedValue({ ok: true, data: [next] });
  view.rerender(<DebugChatPanel bot={{ ...bot, id: 'different' }} authenticatedUserId="197262" />);
  await waitFor(() => expect(screen.getByLabelText('历史会话')).toHaveTextContent('新 Bot 会话'));
  await act(async () => { finish({ ok: true, data: null }); });
  expect(screen.getByLabelText('历史会话')).toHaveTextContent('新 Bot 会话');
});

test('只读查看不能删除会话', async () => {
  sessions.mockResolvedValue({ ok: true, data: debugSessions });
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" composerDisabled />);
  await waitFor(() => expect(screen.getByLabelText('历史会话')).toHaveTextContent('钉钉会话'));
  expect(screen.getByLabelText('删除当前会话')).toBeDisabled();
});


test.each(['PENDING', 'PROVISIONING', 'FAILED'])('草稿容器 %s 时不加载会话或允许创建，ACTIVE 后恢复', async (rawStatus) => {
  const draft = { ...bot, serviceMode: 'service' as const, rawPublishStatus: 'DRAFT', rawStatus };
  const view = render(<DebugChatPanel bot={draft} authenticatedUserId="197262" />);
  await waitFor(() => expect(screen.getByLabelText('新建会话')).toBeDisabled());
  expect(botSessionService.listSessions).not.toHaveBeenCalled();
  view.rerender(<DebugChatPanel bot={{ ...draft, rawStatus: 'ACTIVE' }} authenticatedUserId="197262" />);
  await waitFor(() => expect(botSessionService.listSessions).toHaveBeenCalled());
  expect(screen.getByLabelText('新建会话')).toBeEnabled();
});
