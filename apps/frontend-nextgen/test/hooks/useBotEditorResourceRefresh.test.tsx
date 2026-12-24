/** @jest-environment jsdom */
import { useBotEditor } from '@/hooks/useBotEditor';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    load: jest.fn(),
    loadCapabilityCandidates: jest.fn(),
    setSkillSetActive: jest.fn(),
    setSkillSetMcp: jest.fn(),
    listResources: jest.fn(),
  },
}));
jest.mock('sonner', () => ({
  toast: { error: jest.fn(), success: jest.fn(), warning: jest.fn() },
}));

const mockedLoad = botEditorService.load as jest.MockedFunction<typeof botEditorService.load>;
const listResources = jest.mocked(botEditorService.listResources);

const folder = (path: string, parentPath: string) => ({
  path, parentPath, name: path.split('/').pop() || '', type: 'folder' as const,
});
const file = (path: string, parentPath: string) => ({
  path, parentPath, name: path.split('/').pop() || '', type: 'file' as const,
});

beforeEach(() => {
  jest.clearAllMocks();
  mockedLoad.mockResolvedValue({
    skills: [], skillSets: [], mcps: [], availableMcps: [], marketSkills: [],
    workshopSkills: [],
    resources: [], screens: [], routines: [], engineStatus: undefined, errors: 0,
  });
});

afterEach(() => jest.clearAllMocks());

it('refreshResources 按父目录在前的顺序重拉根目录与已加载子目录，让对话产出文件立即可见', async () => {
  // 第一段：根目录仅 docs 目录；用户展开 docs 后加载其子项。
  listResources.mockImplementation(async (_botId, directory) => {
    if (directory === '') return [folder('docs', '')];
    if (directory === 'docs') return [file('draft.md', 'docs')];
    return [];
  });

  const { result } = renderHook(() => useBotEditor('bot-1', true, 'space-1', true, 'owner-1'));
  await waitFor(() => expect(result.current.resourceLoadedPaths).toEqual(['']));
  await act(async () => {
    await result.current.loadResourceDirectory('docs');
  });
  expect(result.current.resourceLoadedPaths).toEqual(['', 'docs']);

  // 第二段：模拟调试对话在根目录产出了新文件（引擎以运行容器为文件源，
  // 只有重新 list 才可见）。
  listResources.mockImplementation(async (_botId, directory) => {
    if (directory === '') return [folder('docs', ''), file('图片优化报告.md', '')];
    if (directory === 'docs') return [file('draft.md', 'docs'), file('nested.md', 'docs')];
    return [];
  });

  await act(async () => {
    await result.current.refreshResources();
  });

  // 根与已加载子目录都重拉了，且根在前、子目录在后（父目录刷新会作废子目录票根，
  // 顺序颠倒子目录的刷新会整批作废）。
  const listedDirectories = listResources.mock.calls.map((call) => call[1]);
  const lastRootIndex = listedDirectories.lastIndexOf('');
  const lastDocsIndex = listedDirectories.lastIndexOf('docs');
  expect(listedDirectories.filter((item) => item === '' || item === 'docs').length).toBeGreaterThanOrEqual(4);
  expect(lastRootIndex).toBeLessThan(lastDocsIndex);
  expect(result.current.resources.map((item) => item.path).sort()).toEqual(
    ['docs', 'draft.md', 'nested.md', '图片优化报告.md'].sort(),
  );
});

it('重拉遇后端错误进入目录错误态而不是抛出', async () => {
  listResources.mockResolvedValueOnce([]);
  const { result } = renderHook(() => useBotEditor('bot-2', true, 'space-1', true, 'owner-1'));
  await waitFor(() => expect(result.current.resourceLoadedPaths).toEqual(['']));

  // 引擎在对话中途不可达：重拉失败不得抛出，进入根目录错误态并保留重试语义。
  listResources.mockImplementation(async () => {
    throw new Error('engine offline');
  });
  await act(async () => {
    await result.current.refreshResources();
  });
  expect(result.current.resourceErrors['']).toBeDefined();
});

it('未启用（enabled=false）时 refreshResources 不发出任何请求', async () => {
  const { result } = renderHook(() => useBotEditor('bot-3', true, 'space-1', false, 'owner-1'));
  await act(async () => {
    await result.current.refreshResources();
  });
  expect(listResources).not.toHaveBeenCalled();
});
