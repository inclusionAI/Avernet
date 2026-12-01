/** @jest-environment jsdom */
import type { BotEditorResource } from '@/domain/botEditor';
import { BotResourceDirectoryPane } from '@/pages/Workspace/components/BotSessionFiles/BotResourceDirectoryPane';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

/**
 * 「Bot 资源目录」只读树（资源抽屉第二 Tab，openspec add-chat-drawer-bot-resource-tab）：
 * 操作集锁定 预览/下载/复制资源路径 —— 无 加文件/新建子目录/删除/引用 入口；
 * 展开/懒加载/重试 与 Bot 详情资源面板同构，数据与寻址全部来自注入（本测试不感知）。
 */

const resources: BotEditorResource[] = [
  { path: 'docs', parentPath: '', name: 'docs', type: 'folder' },
  { path: 'docs/README.md', parentPath: 'docs', name: 'README.md', type: 'file', size: 2048 },
  { path: 'AGENTS.md', parentPath: '', name: 'AGENTS.md', type: 'file' },
];

function renderPane(overrides: Partial<Parameters<typeof BotResourceDirectoryPane>[0]['source']> = {}) {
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
  return { source, ...render(<BotResourceDirectoryPane source={source} />) };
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
  it('只读操作集：预览/下载/复制路径在，加文件/新建子目录/删除一律不渲染', () => {
    renderPane();
    // 根级文件行（子行在展开用例中覆盖）
    expect(screen.getByRole('button', { name: '预览AGENTS.md' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '下载文件AGENTS.md' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '复制路径AGENTS.md' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '向docs添加文件' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '在docs中新建子目录' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除docs' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除AGENTS.md' })).not.toBeInTheDocument();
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
