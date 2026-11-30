/** @jest-environment jsdom */
import { useBotSessionFiles } from '@/pages/Workspace/hooks/useBotSessionFiles';
import { useBotSessionFilesFeature } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { useBotSessionFileUpload } from '@/pages/Workspace/hooks/useBotSessionFileUpload';
import { useBotSessionBotResources } from '@/pages/Workspace/hooks/useBotSessionBotResources';
import { useBotSessionFilePreview } from '@/pages/Workspace/hooks/useBotSessionFilePreview';
import { useBotSkills } from '@/pages/Workspace/hooks/useBotSkills';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import { beforeEach, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { toast } from 'sonner';

// 资源面板跳转入口引入 history：jsdom 下真实 @umijs/max 会拉起 esbuild 触发
// Buffer invariant 失败，按项目既有惯例用轻量桩替换（见 appRuntime.test.ts 等）。
jest.mock('@umijs/max', () => ({ history: { push: () => undefined, replace: () => undefined } }));
jest.mock('@/pages/Workspace/hooks/useBotSessionFiles');
jest.mock('@/pages/Workspace/hooks/useBotSessionFileUpload');
jest.mock('@/pages/Workspace/hooks/useBotSessionBotResources');
jest.mock('@/pages/Workspace/hooks/useBotSkills');
jest.mock('sonner');
jest.mock('@/pages/Workspace/hooks/useBotSessionFilePreview');

const mockedUseBotSessionFiles = useBotSessionFiles as jest.Mock;
const mockedUseBotSessionFileUpload = useBotSessionFileUpload as jest.Mock;
const mockedUseBotSessionBotResources = useBotSessionBotResources as jest.Mock;
const mockedUseBotSkills = useBotSkills as jest.Mock;

const bot: ChatBotView = {
  botId: 'bot:2088',
  realBotId: 'bot',
  ownerId: '2088',
  displayName: 'Bot',
  online: true,
  chatable: true,
};
const session: BotChatSessionView = {
  sessionId: 'session-1',
  botId: bot.botId,
  title: 'Session',
  messageCount: 0,
  gmtModified: '',
  gmtCreate: '',
};

beforeEach(() => {
  jest.mocked(useBotSessionFilePreview).mockReturnValue({ kind: 'other', status: 'unsupported', contentUrl: null, text: null, truncated: false, errorMessage: null });
  // 「Bot 资源目录」Tab 数据源默认空目录：tabEnabled 判定（hidden:false）走真实路径，
  // 各用例只关心自己注入的形状；具体引用用例用 mockReturnValueOnce 覆盖。
  mockedUseBotSessionBotResources.mockReturnValue({
    resources: [],
    loadingPaths: [] as string[],
    loadedPaths: [''],
    errors: {} as Record<string, string>,
    rootReady: true,
    hidden: false,
    loadDirectory: jest.fn().mockResolvedValue(undefined),
    retry: jest.fn().mockResolvedValue(undefined),
    preview: jest.fn().mockResolvedValue({ kind: 'text' as const, content: '# hi', contentType: 'text/markdown' }),
    download: jest.fn().mockResolvedValue(undefined),
    copyPath: jest.fn().mockResolvedValue(undefined),
  });
  mockedUseBotSessionFiles.mockReturnValue({
    readyFiles: [],
    isLoadingList: false,
    refresh: jest.fn(),
    deleteFile: jest.fn(),
    downloadFile: jest.fn(),
  });
  mockedUseBotSessionFileUpload.mockReturnValue({
    tasks: [],
    isUploading: false,
    submit: jest.fn(),
    removeTask: jest.fn(),
    cancelAll: jest.fn(),
  });
  mockedUseBotSkills.mockReturnValue({ skills: [], isLoading: false, loadSkills: jest.fn() });
});

it('托管 Bot 的 / 命令保留 skill 入口', () => {
  const { result } = renderHook(() => useBotSessionFilesFeature(bot, session, 'human_900003', jest.fn()));

  const items = result.current.command.categories[0]?.items ?? [];
  expect(items.map((item) => item.name)).toContain('skill');
  expect(mockedUseBotSessionFiles).toHaveBeenLastCalledWith(
    'bot', 'session-1', 'human_900003', '2088', 'human_900003', undefined, undefined,
  );
});

it('好友 Bot 的 / 命令不展示 skill 入口', () => {
  const { result } = renderHook(() =>
    useBotSessionFilesFeature({ ...bot, isFriendBot: true }, session, 'human_900003', jest.fn()),
  );

  const items = result.current.command.categories[0]?.items ?? [];
  expect(items.map((item) => item.name)).toEqual(['file', 'clear']);
  expect(mockedUseBotSessionFiles).toHaveBeenLastCalledWith('bot', 'session-1', 'human_900003', '2088', 'human_900003', undefined, undefined);
});

it.each([false, true])('桌面 Bot（团队协作=%s）可懒加载技能，但不加载会话文件', async (isTeamBot) => {
  const loadSkills = jest.fn(async () => [
    { skillId: 's1', name: 'task-loop', active: true, description: '执行任务', category: 'general' },
  ]);
  mockedUseBotSkills.mockReturnValue({ skills: [], isLoading: false, loadSkills });
  const { result } = renderHook(() => useBotSessionFilesFeature(
    { ...bot, botType: 'desktop', isTeamBot }, session, 'human_900003', jest.fn(),
  ));
  const skillEntry = () => result.current.command.categories[0].items!.find((item) => item.name === 'skill')!;
  expect(loadSkills).not.toHaveBeenCalled();
  await act(async () => { result.current.command.onSelect?.(skillEntry()); });
  expect(loadSkills).toHaveBeenCalledTimes(1);
  expect(skillEntry().subConfig!.categories[0].items?.map((item) => item.name)).toEqual(['task-loop']);
  expect(skillEntry().subConfig!.categories[0].items?.[0].preventInsert).toBe(true);
  expect(result.current.command.categories[0].items?.some((item) => item.name === 'file')).toBe(false);
  expect(jest.mocked(useBotSessionFiles).mock.results.at(-1)!.value.refresh).not.toHaveBeenCalled();
  expect(mockedUseBotSessionFiles.mock.calls.at(-1)?.[0]).toBeNull();
  expect(mockedUseBotSessionFileUpload.mock.calls.at(-1)?.[0]).toBeNull();
});

it.each(['personal', 'service'])('Teclaw %s 禁用所有会话文件入口，但保留技能、MCP 和 CLI', async (botType) => {
  const loadSkills = jest.fn(async () => []);
  mockedUseBotSkills.mockReturnValue({ skills: [], isLoading: false, loadSkills });
  const { result } = renderHook(() => useBotSessionFilesFeature(
    { ...bot, botType, engine: 'teclaw' }, session, 'human_900003', jest.fn(),
  ));
  expect(result.current.filesSupported).toBe(false);
  expect(result.current.featureNode).toBeNull();
  expect(result.current.command.categories[0].items?.map((item) => item.name)).toEqual(['skill', 'mcp', 'cli', 'clear']);
  await act(async () => {
    result.current.openFileDrawer();
    result.current.openUpload();
    result.current.fileChip.onPick(jest.fn(), jest.fn());
    result.current.command.onSelect?.(result.current.command.categories[0].items![0]);
  });
  expect(loadSkills).toHaveBeenCalledTimes(1);
  expect(result.current.fileDrawerOpen).toBe(false);
  expect(mockedUseBotSessionFiles.mock.calls.at(-1)?.[0]).toBeNull();
  expect(mockedUseBotSessionFileUpload.mock.calls.at(-1)?.[0]).toBeNull();
  expect(jest.mocked(useBotSessionFiles).mock.results.at(-1)!.value.refresh).not.toHaveBeenCalled();
});

it.each([
  { chatable: false, isFriendBot: false },
  { chatable: true, isFriendBot: true },
])('桌面 Bot 不具备技能访问资格时不装配命令：%j', async (access) => {
  const { result } = renderHook(() => useBotSessionFilesFeature(
    { ...bot, botType: 'desktop', ...access }, session, 'human_900003', jest.fn(),
  ));
  expect(result.current.command.categories[0].items?.some((item) => item.name === 'skill')).toBe(false);
});

it('对话资源面板点击外部收起，入口再次点击不会先关闭又打开', () => {
  function Fixture() {
    const files = useBotSessionFilesFeature(bot, session, 'human_900003', jest.fn());
    return (
      <>
        <button
          type="button"
          data-workspace-panel-trigger
          onClick={files.fileDrawerOpen ? files.closeFileDrawer : files.openFileDrawer}
        >
          资源入口
        </button>
        <button type="button">聊天消息</button>
        {files.featureNode}
      </>
    );
  }
  render(<Fixture />);
  const trigger = screen.getByText('资源入口');
  fireEvent.click(trigger);
  // 内联副屏常挂：展开/收起用宽度表达，关闭不再卸载容器。
  const drawer = screen.getByLabelText('资源管理面板');
  expect(drawer).toHaveStyle({ width: '380px' });
  fireEvent.pointerDown(trigger);
  fireEvent.click(trigger);
  expect(drawer).toHaveStyle({ width: '0px' });
  expect(drawer).toHaveClass('opacity-0', 'pointer-events-none');
  fireEvent.click(trigger);
  expect(drawer).toHaveStyle({ width: '380px' });
  fireEvent.pointerDown(screen.getByText('聊天消息'));
  expect(drawer).toHaveStyle({ width: '0px' });
});

it('资源目录文件「引用」：路径文本直插输入框收件位并收抽屉提示（替代 复制→关面板→粘贴）', () => {
  // mockReturnValue 而非 Once：开抽屉/切 Tab 触发多次重渲染，Once 会在第二次调用后
  // 回落到 beforeEach 的空目录默认值，目录树渲染成「工作区为空」。
  mockedUseBotSessionBotResources.mockReturnValue({
    resources: [{ path: 'AGENTS.md', parentPath: '', name: 'AGENTS.md', type: 'file' }],
    loadingPaths: [] as string[],
    loadedPaths: [''],
    errors: {} as Record<string, string>,
    rootReady: true,
    hidden: false,
    loadDirectory: jest.fn().mockResolvedValue(undefined),
    retry: jest.fn().mockResolvedValue(undefined),
    preview: jest.fn().mockResolvedValue({ kind: 'text' as const, content: '# hi', contentType: 'text/markdown' }),
    download: jest.fn().mockResolvedValue(undefined),
    copyPath: jest.fn().mockResolvedValue(undefined),
  });
  const sender = { insert: jest.fn(), focus: jest.fn() };
  function Fixture() {
    const feature = useBotSessionFilesFeature(bot, session, 'human_900003', jest.fn());
    // senderRef 对外是只读 RefObject（React.RefObject.current readonly）：运行时本就可写，测试注入桩需脱掉只读外壳。
    (feature.senderRef as { current: typeof sender | null }).current = sender;
    return (
      <>
        <button type="button" onClick={() => feature.openFileDrawer()}>资源入口</button>
        {feature.featureNode}
      </>
    );
  }
  render(<Fixture />);
  fireEvent.click(screen.getByText('资源入口'));
  fireEvent.click(screen.getByRole('tab', { name: 'Bot 资源目录' }));
  fireEvent.click(screen.getByRole('button', { name: '引用AGENTS.md' }));
  // 路径文本入收件位（无 resource_id 不转 chip）、焦点回输入框
  expect(sender.insert).toHaveBeenCalledWith('AGENTS.md', 'end');
  expect(sender.focus).toHaveBeenCalled();
  expect(toast.success).toHaveBeenCalledWith('已引用「AGENTS.md」');
  // 抽屉收起（内联副屏宽度表达）
  const drawer = screen.getByLabelText('资源管理面板');
  expect(drawer).toHaveClass('opacity-0', 'pointer-events-none');
});

it.each([
  ['team service', { isTeamBot: true, botType: 'service' }, 'online'],
  ['friend service', { isFriendBot: true, botType: 'service' }, 'online'],
  ['team personal', { isTeamBot: true, botType: 'personal' }, undefined],
  ['friend personal', { isFriendBot: true, botType: 'personal' }, undefined],
  ['my online service', { botType: 'service', runtimeStage: 'online' as const }, 'online'],
  ['my personal', { botType: 'personal', runtimeStage: 'draft' as const }, undefined],
  ['my service', { botType: 'service', runtimeStage: 'draft' as const }, undefined],
])('%s files and uploads use the selected conversation stage', (_label, override, stage) => {
  const target = { ...bot, ...override };
  renderHook(() => useBotSessionFilesFeature(target, session, 'human_900003', jest.fn()));
  expect(mockedUseBotSessionFiles.mock.calls.at(-1)).toEqual([
    'bot',
    'session-1',
    'human_900003',
    '2088',
    'human_900003',
    stage ?? undefined,
    undefined,
  ]);
  expect(mockedUseBotSessionFileUpload.mock.calls.at(-1)).toEqual([
    'bot',
    'session-1',
    'human_900003',
    '2088',
    // 对话模块统一携带当前会话主体，后端再区分 Caller 独立实例或共享运行时。
    'human_900003',
    stage ?? undefined,
    undefined,
  ]);
});

it('团队服务 Bot 资源面板将 online 阶段传递给预览 Hook', () => {
  function Fixture() {
    const files = useBotSessionFilesFeature(
      { ...bot, isTeamBot: true, botType: 'service' },
      session,
      'viewer',
      jest.fn(),
    );
    return (
      <>
        <button type="button" onClick={files.openFileDrawer}>Open files</button>
        {files.featureNode}
      </>
    );
  }
  render(<Fixture />);
  fireEvent.click(screen.getByText('Open files'));
  expect(useBotSessionFilePreview).toHaveBeenLastCalledWith(null, expect.objectContaining({ stage: 'online' }));
  expect(useBotSessionFilePreview).toHaveBeenLastCalledWith(
    null,
    expect.objectContaining({ friendUserId: 'viewer', stage: 'online', userId: 'viewer' }),
  );
});

it('好友 Bot 资源面板将好友身份传递给预览 Hook(2026-11-19 需求追加:预览内容链携带 f_user_id)', () => {
  function Fixture() {
    const files = useBotSessionFilesFeature(
      { ...bot, isFriendBot: true, botType: 'service' },
      session,
      'viewer',
      jest.fn(),
    );
    return (
      <>
        <button type="button" onClick={files.openFileDrawer}>Open friend files</button>
        {files.featureNode}
      </>
    );
  }
  render(<Fixture />);
  fireEvent.click(screen.getByText('Open friend files'));
  expect(useBotSessionFilePreview).toHaveBeenLastCalledWith(
    null,
    expect.objectContaining({ friendUserId: 'viewer', stage: 'online', userId: 'viewer' }),
  );
});

it.each(['draft', 'verify', 'online'] as const)('debug stage override %s applies to file list, uploads and preview', (stage) => {
  function Fixture() {
    const files = useBotSessionFilesFeature(
      { ...bot, botType: 'service', runtimeStage: stage },
      session,
      'viewer',
      jest.fn(),
      stage,
      { subjectScoped: false },
    );
    return <><button type="button" onClick={files.openFileDrawer}>Open debug files</button>{files.featureNode}</>;
  }
  render(<Fixture />);
  fireEvent.click(screen.getByText('Open debug files'));
  expect(mockedUseBotSessionFiles).toHaveBeenLastCalledWith('bot', 'session-1', 'viewer', '2088', undefined, stage, undefined);
  expect(mockedUseBotSessionFileUpload).toHaveBeenLastCalledWith('bot', 'session-1', 'viewer', '2088', undefined, stage, undefined);
  expect(useBotSessionFilePreview).toHaveBeenLastCalledWith(null, expect.objectContaining({ stage }));
});

it.each(['draft', 'verify', 'online'] as const)('debug stage override %s applies to file list, uploads and preview', (stage) => {
  function Fixture() {
    const files = useBotSessionFilesFeature({ ...bot, botType: 'service', runtimeStage: stage }, session, 'viewer', jest.fn(), stage, { subjectScoped: false });
    return <><button type="button" onClick={files.openFileDrawer}>Open debug files</button>{files.featureNode}</>;
  }
  render(<Fixture />);
  fireEvent.click(screen.getByText('Open debug files'));
  expect(mockedUseBotSessionFiles).toHaveBeenLastCalledWith('bot', 'session-1', 'viewer', '2088', undefined, stage, undefined);
  expect(mockedUseBotSessionFileUpload).toHaveBeenLastCalledWith('bot', 'session-1', 'viewer', '2088', undefined, stage, undefined);
  expect(useBotSessionFilePreview).toHaveBeenLastCalledWith(null, expect.objectContaining({ stage }));
});
