/** @jest-environment jsdom */
import type { BotEditorResource } from '@/domain/botEditor';
import { useBotSessionBotResources } from '@/pages/Workspace/hooks/useBotSessionBotResources';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botEditorService');
jest.mock('@/hooks/useResourcePathClipboard', () => ({
  useResourcePathClipboard: () => jest.fn().mockResolvedValue(undefined),
}));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const service = jest.mocked(botEditorService);
const scope = { stage: 'online' as const, deviceUuid: 'dev-9' };
const rootRows: BotEditorResource[] = [
  { path: 'docs', parentPath: '', name: 'docs', type: 'folder' },
  { path: 'README.md', parentPath: '', name: 'README.md', type: 'file' },
];

type Options = Parameters<typeof useBotSessionBotResources>[0];

function renderBotResources(overrides: Partial<Options> = {}) {
  const options: Options = { botId: 'bot-1', ownerId: 'owner-1', stage: 'online', deviceUuid: 'dev-9', enabled: true, ...overrides };
  return renderHook((next: Options = options) => useBotSessionBotResources(next), { initialProps: options });
}

beforeEach(() => {
  jest.clearAllMocks();
  service.listResources.mockResolvedValue(rootRows);
  service.previewResource.mockResolvedValue({ kind: 'text', content: '# hi', contentType: 'text/markdown' });
  service.downloadResource.mockResolvedValue(new Blob(['x']));
  service.downloadResourceDirectory.mockResolvedValue(new Blob(['x']));
  jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
});

describe('useBotSessionBotResources（会话侧 Bot 资源目录数据源，openspec add-chat-drawer-bot-resource-tab）', () => {
  it('enabled 即探测根目录一次：静默 + 会话运行环境寻址（stage/device_uuid 与 owner_id 并存）', async () => {
    const { result } = renderBotResources();
    await waitFor(() => expect(service.listResources).toHaveBeenCalledTimes(1));
    expect(service.listResources).toHaveBeenCalledWith('bot-1', '', 'owner-1', true, scope);

    await waitFor(() => expect(result.current.rootReady).toBe(true));
    expect(result.current.resources).toEqual(rootRows);
    expect(result.current.loadedPaths).toContain('');
    expect(result.current.hidden).toBe(false);
  });

  it('enabled=false（抽屉未开/好友 Bot）不发起任何探测', () => {
    renderBotResources({ enabled: false });
    expect(service.listResources).not.toHaveBeenCalled();
  });

  it('个人 Bot 不携带 stage/device_uuid（后端缺省 draft，请求形态与既有调用面一致）', async () => {
    renderBotResources({ stage: undefined, deviceUuid: undefined });
    await waitFor(() => expect(service.listResources).toHaveBeenCalledTimes(1));
    expect(service.listResources).toHaveBeenCalledWith('bot-1', '', 'owner-1', true, undefined);
  });

  it('首拉 404（后端 masked）→ hidden 信号，不落下错误条；掩膜期间不重复探测', async () => {
    service.listResources.mockRejectedValueOnce(Object.assign(new Error('not found'), { status: 404 }));
    const { result, rerender } = renderBotResources();
    await waitFor(() => expect(result.current.hidden).toBe(true));
    expect(result.current.errors).toEqual({});

    // 关抽屉再开：同身份保持隐藏，不再为注定 404 的目录重复打请求。
    rerender({ botId: 'bot-1', ownerId: 'owner-1', stage: 'online', deviceUuid: 'dev-9', enabled: false });
    rerender({ botId: 'bot-1', ownerId: 'owner-1', stage: 'online', deviceUuid: 'dev-9', enabled: true });
    expect(result.current.hidden).toBe(true);
    expect(service.listResources).toHaveBeenCalledTimes(1);
  });

  it('非 404 失败 → 根目录错误条 + 重试态（rootReady 进入错误态而非无限加载）', async () => {
    service.listResources.mockRejectedValueOnce(new Error('boom'));
    const { result } = renderBotResources();
    await waitFor(() => expect(result.current.errors['']).toBe('资源加载失败，请重试'));
    expect(result.current.hidden).toBe(false);
    expect(result.current.rootReady).toBe(true);

    // 重试成功后错误清除、树就绪
    service.listResources.mockResolvedValueOnce(rootRows);
    await act(async () => {
      await result.current.retry('');
    });
    await waitFor(() => expect(result.current.rootReady).toBe(true));
    expect(result.current.errors['']).toBeUndefined();
  });

  it('loadDirectory 按目录懒加载并携带寻址；retry 即同一通道', async () => {
    const { result } = renderBotResources();
    await waitFor(() => expect(service.listResources).toHaveBeenCalledTimes(1));

    const childRows: BotEditorResource[] = [{ path: 'docs/guide', parentPath: 'docs', name: 'guide', type: 'folder' }];
    service.listResources.mockResolvedValueOnce(childRows);
    await act(async () => {
      await result.current.loadDirectory('docs');
    });
    expect(service.listResources).toHaveBeenLastCalledWith('bot-1', 'docs', 'owner-1', true, scope);
    expect(result.current.loadedPaths).toEqual(expect.arrayContaining(['', 'docs']));
    expect(result.current.resources).toEqual(expect.arrayContaining(childRows));
  });

  it('预览 / 下载走同一寻址 scope；文件夹下载走 download-dir 通道', async () => {
    const { result } = renderBotResources();
    await waitFor(() => expect(service.listResources).toHaveBeenCalledTimes(1));

    await act(async () => {
      await result.current.preview('README.md');
    });
    expect(service.previewResource).toHaveBeenCalledWith('bot-1', 'README.md', 'owner-1', scope);

    await act(async () => {
      await result.current.download('README.md', 'file');
    });
    expect(service.downloadResource).toHaveBeenCalledWith('bot-1', 'README.md', 'owner-1', scope);

    await act(async () => {
      await result.current.download('docs', 'folder');
    });
    expect(service.downloadResourceDirectory).toHaveBeenCalledWith('bot-1', 'docs', 'owner-1', scope);
  });

  it('复制路径复用 resourcePathClipboard 通道（工作区相对路径，粘贴即引用）', async () => {
    const { result } = renderBotResources();
    await expect(result.current.copyPath('docs/README.md')).resolves.toBeUndefined();
  });
});
