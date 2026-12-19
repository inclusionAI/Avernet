/** @jest-environment jsdom */
import type { BotEditorResource } from '@/domain/botEditor';
import { BotResourceDirectoryPane } from '@/pages/Workspace/components/BotSessionFiles/BotResourceDirectoryPane';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

/**
 * 「Bot 资源目录」只读树（资源抽屉第二 Tab，openspec add-chat-drawer-bot-resource-tab）：
 * 操作集 预览/引用/下载/复制资源路径 —— 无 加文件/新建子目录/删除 入口；
 * 「引用」按钮仅注入 onReferenceFile 时渲染（目录行不渲染）；
 * 展开/懒加载/重试 与 Bot 详情资源面板同构，数据与寻址全部来自注入（本测试不感知）。
 */

const resources: BotEditorResource[] = [
  { path: 'docs', parentPath: '', name: 'docs', type: 'folder' },
  { path: 'docs/README.md', parentPath: 'docs', name: 'README.md', type: 'file', size: 2048 },
  { path: 'AGENTS.md', parentPath: '', name: 'AGENTS.md', type: 'file' },
  // 门禁用例夹具：二进制类型（目录 API 无内容链路，应禁用预览）。
  { path: '打包资料.xlsx', parentPath: '', name: '打包资料.xlsx', type: 'file', size: 2048 },
];

function renderPane(
  overrides: Partial<Parameters<typeof BotResourceDirectoryPane>[0]['source']> = {},
  paneProps: {
    onReferenceFile?: (path: string) => void;
    onOpenPreview?: (path: string) => void;
  } = {},
) {
  const source = {
    resources,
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
    ...overrides,
  };
  return { source, ...render(<BotResourceDirectoryPane source={source} {...paneProps} />) };
}

beforeEach(() => {
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class ResizeObserverMock {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

describe('BotResourceDirectoryPane（只读树，聊天副屏 Bot 资源目录 Tab）', () => {
  it('只读操作集：预览/下载/复制路径在，加文件/新建子目录/删除一律不渲染；未注入引用回调时引用按钮同样不渲染', () => {
    renderPane();
    // 根级文件行（子行在展开用例中覆盖）
    expect(screen.getByRole('button', { name: '预览AGENTS.md' })).toBeInTheDocument();
    // 只读态显式预览入口（2026-12-04 验收）：文件行有、目录行无
    expect(screen.getByRole('button', { name: '预览文件AGENTS.md' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '预览文件docs' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '下载文件AGENTS.md' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '复制路径AGENTS.md' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '引用AGENTS.md' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '向docs添加文件' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '在docs中新建子目录' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除docs' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除AGENTS.md' })).not.toBeInTheDocument();
  });

  it('注入 onReferenceFile：文件行「引用」按钮回调工作区相对路径（深层带目录前缀），目录行不渲染', () => {
    const onReferenceFile = jest.fn();
    renderPane({ loadedPaths: ['', 'docs'] }, { onReferenceFile });
    fireEvent.click(screen.getByRole('button', { name: '展开docs' }));
    // 深层文件引用路径携带目录前缀（与复制路径同源 item.path）
    fireEvent.click(screen.getByRole('button', { name: '引用README.md' }));
    expect(onReferenceFile).toHaveBeenCalledWith('docs/README.md');
    fireEvent.click(screen.getByRole('button', { name: '引用AGENTS.md' }));
    expect(onReferenceFile).toHaveBeenLastCalledWith('AGENTS.md');
    // 目录行不渲染引用按钮；引用走直插回调、不再触发剪贴板
    expect(screen.queryByRole('button', { name: '引用docs' })).not.toBeInTheDocument();
  });

  it('预览走下钻回调（2026-12-04 验收）：可预览行点击回调路径；二进制门禁行本体与预览钮禁用', () => {
    const onOpenPreview = jest.fn();
    renderPane({}, { onOpenPreview });
    // 文本文件可预览：行本体点击回调工作区相对路径（上层切下钻 PreviewPane）
    fireEvent.click(screen.getByRole('button', { name: '预览AGENTS.md' }));
    expect(onOpenPreview).toHaveBeenCalledWith('AGENTS.md');
    // 二进制门禁：行本体用 aria-disabled（不灰整行文件名、路径 Tooltip 保留），
    // 操作簇预览钮原生禁用并 Tooltip 说明原因；复制路径/下载不受门禁影响
    expect(screen.getByRole('button', { name: '预览打包资料.xlsx' })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: '预览文件打包资料.xlsx' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '复制路径打包资料.xlsx' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '下载文件打包资料.xlsx' })).toBeEnabled();
  });

  it('深层文件复制路径携带目录前缀（工作区相对路径，粘贴即引用）', () => {
    const { source } = renderPane({ loadedPaths: ['', 'docs'] });
    fireEvent.click(screen.getByRole('button', { name: '展开docs' }));
    fireEvent.click(screen.getByRole('button', { name: '复制路径README.md' }));
    expect(source.copyPath).toHaveBeenCalledWith('docs/README.md');
    fireEvent.click(screen.getByRole('button', { name: '下载文件README.md' }));
    expect(source.download).toHaveBeenCalledWith('docs/README.md', 'file');
    // 根级文件复制不带目录前缀
    fireEvent.click(screen.getByRole('button', { name: '复制路径AGENTS.md' }));
    expect(source.copyPath).toHaveBeenLastCalledWith('AGENTS.md');
  });

  it('展开目录懒加载一次；已加载目录再收起再展开不重复请求', () => {
    const { source } = renderPane({ loadedPaths: ['', 'docs'] });
    fireEvent.click(screen.getByRole('button', { name: '展开docs' }));
    expect(source.loadDirectory).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '收起docs' }));
    fireEvent.click(screen.getByRole('button', { name: '展开docs' }));
    expect(source.loadDirectory).not.toHaveBeenCalled();
  });

  it('未加载目录展开即懒加载该目录', () => {
    const { source } = renderPane({ loadedPaths: [''] });
    fireEvent.click(screen.getByRole('button', { name: '展开docs' }));
    expect(source.loadDirectory).toHaveBeenCalledWith('docs');
  });

  it('目录加载失败呈现错误条并可重试；不隐藏（非 404 由数据源裁决）', () => {
    const { source } = renderPane({ errors: { docs: '资源加载失败，请重试' } });
    expect(screen.getByRole('alert')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(source.retry).toHaveBeenCalledWith('docs');
  });

  it('根加载态与空态互斥：未就绪显示加载中，就绪且空显示工作区为空', () => {
    const { rerender, source } = renderPane({ resources: [], rootReady: false });
    expect(screen.getByRole('status')).toHaveTextContent('正在加载资源目录…');
    expect(screen.queryByText('工作区为空')).not.toBeInTheDocument();

    rerender(<BotResourceDirectoryPane source={{ ...source, resources: [], rootReady: true }} />);
    expect(screen.getByText('工作区为空')).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
