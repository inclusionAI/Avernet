/** @jest-environment jsdom */
import Page from '@/pages/BotWorkshop/Detail';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotSessionFilesFeature } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { botSessionService } from '@/services/workspace/botSessionService';
import type { BotLifecycle, BotRuntimeStage } from '@/domain/botWorkshop';
import { render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom';

let mockSearch = '';
let mockLifecycle: BotLifecycle = 'running';
jest.mock('@umijs/max', () => ({ useLocation: () => ({ search: mockSearch }) }));
jest.mock('@/hooks/useBotWorkshopEditorIdentity', () => ({
  useBotWorkshopEditorIdentity: () => ({ ready: true, userId: 'viewer' }),
}));
jest.mock('@/hooks/useBotWorkshopDetail', () => ({ useBotWorkshopDetail: () => ({ bot: {
  id: 'bot', name: 'Service', ownerId: 'owner', serviceMode: 'service',
  lifecycle: mockLifecycle, deployment: 'cloud', runtime: { engine: 'openclaw' },
} }) }));
jest.mock('@/hooks/useBotEditor', () => ({ useBotEditor: jest.fn(() => ({})) }));
jest.mock('@/hooks/useBotAdvancedConfig', () => ({ useBotAdvancedConfig: jest.fn(() => ({})) }));
jest.mock('@/hooks/useDesktopFolder', () => ({ useDesktopFolder: () => jest.fn() }));
jest.mock('@/hooks/useSpaceContext', () => ({ useSpaceContext: () => undefined }));
jest.mock('@/pages/BotWorkshop/Detail/useBotEditorPanels', () => ({
  useBotEditorPanels: () => ({ panels: [], additionalTabs: [] }),
}));
jest.mock('@/pages/BotWorkshop/Detail/useHostingTabs', () => ({
  useHostingTabs: () => ({ tab: 'escort', more: undefined, visibleMainTabs: [] }),
}));
jest.mock('@/pages/BotWorkshop/Detail/DetailHeader', () => ({ DetailHeader: () => null }));
jest.mock('@/pages/BotWorkshop/Detail/DetailNavigation', () => ({ DetailNavigation: () => null }));
jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotSessionFilesFeature', () => ({
  useBotSessionFilesFeature: jest.fn(() => ({ featureNode: null, cancelUploads: jest.fn() })),
}));
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({ useBotModels: () => ({ models: [], loading: false }) }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), listModels: jest.fn() },
}));
let mockComposerDisabled: boolean | undefined;
let mockComposerPlaceholder: string | undefined;
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: (props: Record<string, unknown>) => {
    mockComposerDisabled = props.composerDisabled as boolean | undefined;
    mockComposerPlaceholder = props.composerDisabledPlaceholder as string | undefined;
    return <div data-testid="composer" />;
  },
}));
beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(botSessionService.listSessions).mockResolvedValue({ ok: true, data: [{
    sessionId: 'debug-session', botId: 'bot', title: 'Debug', messageCount: 0, gmtCreate: '', gmtModified: '',
  }] });
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages: [], isRequesting: false }, connectionStatus: 'disconnected', send: jest.fn(), stop: jest.fn(),
  } as unknown as ReturnType<typeof useBotChat>);
});
it.each<[string, BotLifecycle, BotRuntimeStage | undefined, BotRuntimeStage]>([
  ['edit', 'running', 'online', 'draft'],
  ['edit', 'running', undefined, 'draft'],
  ['edit', 'draft', 'draft', 'draft'],
  ['edit', 'running', 'verify', 'verify'],
  ['edit', 'prestable', 'online', 'verify'],
  ['view', 'running', 'online', 'online'],
  ['view', 'running', undefined, 'online'],
  ['view', 'prestable', 'verify', 'verify'],
])('%s lifecycle=%s route=%s uses %s for debug requests and file feature', async (mode, lifecycle, stage, expected) => {
  mockLifecycle = lifecycle;
  mockSearch = `?id=bot&type=${mode}${stage ? `&runtime_stage=${stage}` : ''}`;
  render(<Page />);
  await waitFor(() => expect(botSessionService.listSessions).toHaveBeenCalledWith(
    expect.objectContaining({ runtimeStage: expected, ownerId: 'owner' }), 'viewer', false,
  ));
  expect(await screen.findByTestId('composer')).toBeInTheDocument();
  expect(useBotChat).toHaveBeenLastCalledWith(expect.objectContaining({ runtimeStage: expected }),
    expect.objectContaining({ sessionId: 'debug-session' }), undefined, expect.any(Function), 'viewer',
    { subjectScoped: false });
  expect(useBotSessionFilesFeature).toHaveBeenLastCalledWith(
    expect.objectContaining({ runtimeStage: expected, ownerId: 'owner' }),
    expect.objectContaining({ sessionId: 'debug-session' }),
    'viewer',
    expect.any(Function),
    expected,
    { subjectScoped: false },
  );
});

it('查看 online 运行态时全面禁用调试输入并提示改走对话页', async () => {
  mockLifecycle = 'running';
  mockSearch = '?id=bot&type=view&runtime_stage=online';
  render(<Page />);
  expect(await screen.findByTestId('composer')).toBeInTheDocument();
  expect(mockComposerDisabled).toBe(true);
  expect(mockComposerPlaceholder).toBe('正式运行的服务Bot请在“对话”中使用');
});

it('编辑模式与线上路由组合不触发调试输入禁用', async () => {
  mockLifecycle = 'running';
  mockSearch = '?id=bot&type=edit&runtime_stage=online';
  render(<Page />);
  expect(await screen.findByTestId('composer')).toBeInTheDocument();
  expect(mockComposerDisabled).toBe(false);
});

it('查看模式下预发(prestable)不显示锁定横幅,配置面板不整页禁用', async () => {
  mockLifecycle = 'prestable';
  mockSearch = '?id=bot&type=view&runtime_stage=verify';
  render(<Page />);
  expect(await screen.findByTestId('composer')).toBeInTheDocument();
  expect(screen.queryByText('试运行验证中，配置已锁定；请在右侧对话区验证 Bot。')).not.toBeInTheDocument();
  const fieldset = document.querySelector('fieldset');
  expect(fieldset).not.toBeNull();
  expect((fieldset as HTMLFieldSetElement).disabled).toBe(false);
  expect(fieldset?.className).not.toContain('pointer-events-none');
  expect(fieldset?.className).not.toContain('opacity-50');
});

it('试运行验证入口(prestable + edit)显示横幅且不整页禁用,editable=false 下传编辑 hook', async () => {
  mockLifecycle = 'prestable';
  mockSearch = '?id=bot&type=edit&runtime_stage=verify';
  render(<Page />);
  expect(await screen.findByText('试运行验证中，配置已锁定；请在右侧对话区验证 Bot。')).toBeInTheDocument();
  // 锁的形式只剩横幅:fieldset 恒不禁用、无 pointer-events 蒙层,面板浏览交互与查看模式一致。
  const fieldset = document.querySelector('fieldset');
  expect(fieldset).not.toBeNull();
  expect((fieldset as HTMLFieldSetElement).disabled).toBe(false);
  expect(fieldset?.className).not.toContain('pointer-events-none');
  expect(fieldset?.className).not.toContain('opacity-50');
  const useBotEditor = jest.requireMock('@/hooks/useBotEditor').useBotEditor as jest.Mock;
  const editorArgs = useBotEditor.mock.calls[useBotEditor.mock.calls.length - 1];
  expect(editorArgs[editorArgs.length - 1]).toBe(false);
  const useBotAdvancedConfig = jest.requireMock('@/hooks/useBotAdvancedConfig').useBotAdvancedConfig as jest.Mock;
  const advancedArgs = useBotAdvancedConfig.mock.calls[useBotAdvancedConfig.mock.calls.length - 1];
  expect(advancedArgs[advancedArgs.length - 1]).toBe(false);
});

it('试运行验证入口的调试文件通道不经编辑服务,按 verify 阶段请求会话文件', async () => {
  mockLifecycle = 'prestable';
  mockSearch = '?id=bot&type=edit&runtime_stage=verify';
  render(<Page />);
  await waitFor(() => expect(botSessionService.listSessions).toHaveBeenCalledWith(
    expect.objectContaining({ runtimeStage: 'verify', ownerId: 'owner' }), 'viewer', false,
  ));
});

it('keeps the task header and online debug conversation while hiding task controls', async () => {
  mockLifecycle = 'running';
  mockSearch = '?id=bot&type=view&runtime_stage=online';
  render(<Page />);

  const taskPanel = within(screen.getByRole('group'));
  expect(taskPanel.getByRole('heading', { name: '任务护航', level: 2 })).toBeInTheDocument();
  expect(taskPanel.getByText('配置护航流程，跟踪并分析 Bot 任务的执行日志。')).toBeInTheDocument();
  for (const label of ['流程配置', '日志分析', '操作指南']) {
    expect(taskPanel.queryByText(label)).not.toBeInTheDocument();
  }
  expect(taskPanel.queryByRole('combobox')).not.toBeInTheDocument();

  const debugPanel = within(screen.getByRole('complementary'));
  expect(debugPanel.getByText('调试对话')).toBeInTheDocument();
  expect(await debugPanel.findByTestId('composer')).toBeInTheDocument();
  expect(debugPanel.getByRole('combobox', { name: '历史会话' })).toBeInTheDocument();
  expect(mockComposerDisabled).toBe(true);
});
