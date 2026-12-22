/** @jest-environment jsdom */

import { ResourcePanel } from '@/components/BotWorkshop/Editor/ResourcePanel';
import type { BotEditorResource } from '@/domain/botEditor';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const resources: BotEditorResource[] = [
  { path: 'docs', parentPath: '', name: 'docs', type: 'folder' },
  { path: 'docs/guide', parentPath: 'docs', name: 'guide', type: 'folder' },
  { path: 'README.md', parentPath: '', name: 'README.md', type: 'file', size: 2048 },
];

function renderPanel(overrides: Partial<Parameters<typeof ResourcePanel>[0]> = {}) {
  const props = {
    resources,
    editable: true,
    onCreateDirectory: jest.fn().mockResolvedValue(undefined),
    onDelete: jest.fn().mockResolvedValue(undefined),
    onUpload: jest.fn().mockResolvedValue(undefined),
    onPreview: jest.fn().mockResolvedValue({ kind: 'text' as const, content: '', contentType: 'text/plain' }),
    onDownload: jest.fn().mockResolvedValue(undefined),
    onCopyPath: jest.fn().mockResolvedValue(undefined),
    onLoadDirectory: jest.fn().mockResolvedValue(undefined),
    loadingPaths: [],
    ...overrides,
  };
  render(<ResourcePanel {...props} />);
  return props;
}

/** 按行热区按钮的 aria-label 精确命中「展开/收起docs」，避免与同名文本节点混淆。 */
function clickDocsName() {
  fireEvent.click(screen.getByRole('button', { name: /^(展开|收起)docs$/ }));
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

test('点击目录行名称区域即展开并懒加载子目录', async () => {
  const { onLoadDirectory } = renderPanel();

  expect(screen.queryByText('guide')).not.toBeInTheDocument();

  clickDocsName();

  expect(onLoadDirectory).toHaveBeenCalledWith('docs');
  expect(await screen.findByText('guide')).toBeInTheDocument();
});

test('按文件名递归搜索并复制完整工作区路径', async () => {
  const onSearch = jest.fn().mockResolvedValue({
    items: [{
      path: 'docs/spec/README.md',
      absolutePath: '/home/admin/workspace/docs/spec/README.md',
      parentPath: '',
      name: 'README.md',
      type: 'file',
      size: 12,
    }],
    truncated: false,
  });
  const onCopyPath = jest.fn().mockResolvedValue(undefined);
  renderPanel({ onSearch, onCopyPath });

  fireEvent.change(screen.getByRole('textbox', { name: '按文件名搜索文件' }), { target: { value: 'readme' } });
  expect(await screen.findByText('README.md')).toBeInTheDocument();
  expect(onSearch).toHaveBeenCalledWith('readme');

  fireEvent.click(screen.getByRole('button', { name: '复制路径README.md' }));
  expect(onCopyPath).toHaveBeenCalledWith('/home/admin/workspace/docs/spec/README.md');
});

test('桌面 Bot 禁用文件搜索', () => {
  const onSearch = jest.fn();
  renderPanel({ desktop: true, onSearch });

  expect(screen.getByRole('textbox', { name: '按文件名搜索文件' })).toBeDisabled();
  expect(onSearch).not.toHaveBeenCalled();
});

test('深层级行按祖先层级渲染缩进导轨', async () => {
  renderPanel();
  clickDocsName();
  await screen.findByText('guide');

  // guide 为 depth-1 目录，其子文件行（不存在则以 guide 自身断言）：guide 行应有 1 根导轨
  const guideRow = screen.getByText('guide').closest('div[data-depth]');
  expect(guideRow).toHaveAttribute('data-depth', '1');
  expect(guideRow?.querySelectorAll('span[aria-hidden][data-rail]').length).toBeGreaterThan(0);
});

test('再次点击名称区域收起目录，且已加载目录不重复请求', async () => {
  const { onLoadDirectory } = renderPanel();

  clickDocsName();
  await screen.findByText('guide');

  clickDocsName();
  expect(screen.queryByText('guide')).not.toBeInTheDocument();

  clickDocsName();
  expect(await screen.findByText('guide')).toBeInTheDocument();
  expect(onLoadDirectory).toHaveBeenCalledTimes(1);
});

test('点击下载不触发展开（操作区与热区互为兄弟节点）', () => {
  const { onLoadDirectory, onDownload } = renderPanel();

  fireEvent.click(screen.getByRole('button', { name: '下载文件夹docs' }));

  expect(onDownload).toHaveBeenCalledWith('docs', 'folder');
  expect(onLoadDirectory).not.toHaveBeenCalled();
  expect(screen.queryByText('guide')).not.toBeInTheDocument();
});

test('目录节点支持向当前目录添加文件并刷新该目录', async () => {
  const { onUpload, onLoadDirectory } = renderPanel();
  const file = new File(['hello'], 'hello.txt', { type: 'text/plain' });

  fireEvent.click(screen.getByRole('button', { name: '向docs添加文件' }));
  fireEvent.change(screen.getByLabelText('资源文件选择'), { target: { files: [file] } });

  expect(onUpload).toHaveBeenCalledWith('docs/hello.txt', file);
  await waitFor(() => expect(onLoadDirectory).toHaveBeenCalledWith('docs'));
});

test('目录节点支持在当前目录新建子文件夹并刷新该目录', async () => {
  const { onCreateDirectory, onLoadDirectory } = renderPanel();

  fireEvent.click(screen.getByRole('button', { name: '在docs中新建子目录' }));
  fireEvent.change(screen.getByPlaceholderText('输入目录名称'), { target: { value: 'assets' } });
  fireEvent.click(screen.getByRole('button', { name: '创建' }));

  expect(onCreateDirectory).toHaveBeenCalledWith('docs/assets');
  await waitFor(() => expect(onLoadDirectory).toHaveBeenCalledWith('docs'));
});

test('新建目录提交中按钮锁定 loading 态，完成后关闭弹窗', async () => {
  let resolveCreate!: () => void;
  const onCreateDirectory = jest.fn().mockImplementation(
    () => new Promise<void>((resolve) => { resolveCreate = resolve; }),
  );
  renderPanel({ onCreateDirectory });

  fireEvent.click(screen.getByRole('button', { name: '新建目录' }));
  fireEvent.change(screen.getByPlaceholderText('输入目录名称'), { target: { value: 'assets' } });
  fireEvent.click(screen.getByRole('button', { name: '创建' }));

  expect(onCreateDirectory).toHaveBeenCalledWith('assets');
  // 提交未返回前 loading 态：创建/取消全部禁用，防止重复提交与中途改路径
  expect(screen.getByRole('button', { name: '创建' })).toBeDisabled();
  expect(screen.getByRole('button', { name: '取消' })).toBeDisabled();

  resolveCreate();
  await waitFor(() => expect(screen.queryByRole('button', { name: '创建' })).not.toBeInTheDocument());
});

test('文件和目录节点都支持复制路径', () => {
  const { onCopyPath } = renderPanel();

  fireEvent.click(screen.getByRole('button', { name: '复制路径docs' }));
  fireEvent.click(screen.getByRole('button', { name: '复制路径README.md' }));

  expect(onCopyPath).toHaveBeenNthCalledWith(1, 'docs');
  expect(onCopyPath).toHaveBeenNthCalledWith(2, 'README.md');
});

test('点击文件名称从右侧抽屉打开预览', async () => {
  const onPreview = jest.fn().mockResolvedValue({ kind: 'text', content: '# TeamClaw', contentType: 'text/markdown' });
  renderPanel({ onPreview });

  fireEvent.click(screen.getByRole('button', { name: '预览README.md' }));

  expect(onPreview).toHaveBeenCalledWith('README.md');
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
  expect(screen.getByText('# TeamClaw')).toBeInTheDocument();
});

test('预览失败（如大文件超限）不打开抽屉且 rejection 不逃逸', async () => {
  // toast 由全局错误通道负责；组件侧吞掉传播即可，否则 dev 下弹 Unhandled Rejection 遮罩
  const onPreview = jest.fn().mockRejectedValue(new Error('File too large for preview'));
  renderPanel({ onPreview });

  fireEvent.click(screen.getByRole('button', { name: '预览README.md' }));

  await waitFor(() => expect(onPreview).toHaveBeenCalled());
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('删除确认弹层内取消不会误折叠已展开目录', async () => {
  const { onLoadDirectory } = renderPanel();

  clickDocsName();
  await screen.findByText('guide');

  fireEvent.click(screen.getByRole('button', { name: '删除docs' }));
  const dialog = await screen.findByRole('alertdialog');
  fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));

  // Radix 弹层经 Portal 渲染，但合成事件沿 React 组件树冒泡；
  // 热区与操作区是兄弟节点，弹层内点击不应冒泡到热区触发折叠。
  expect(await screen.findByText('guide')).toBeInTheDocument();
  expect(onLoadDirectory).toHaveBeenCalledTimes(1);
});

test('目录加载失败后重试成功保持展开，根刷新失效后收起', async () => {
  const load = jest.fn().mockResolvedValue(undefined);
  const retry = jest.fn().mockResolvedValue(undefined);
  const props = { resources, editable: true, onCreateDirectory: jest.fn(), onDelete: jest.fn(), onUpload: jest.fn(), onPreview: jest.fn(), onDownload: jest.fn(), onCopyPath: jest.fn(), onLoadDirectory: load, onRetry: retry };
  const { rerender } = render(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['']} errors={{}} />);
  clickDocsName();
  rerender(<ResourcePanel {...props} loadingPaths={['docs']} loadedPaths={['']} errors={{}} />);
  expect(screen.getByRole('button', { name: '收起docs' })).toBeInTheDocument();
  rerender(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['']} errors={{ docs: '资源加载失败，请重试' }} />);
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(retry).toHaveBeenCalledWith('docs');
  rerender(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['', 'docs']} errors={{}} />);
  expect(screen.getByRole('button', { name: '收起docs' })).toBeInTheDocument();
  expect(screen.getByText('guide')).toBeInTheDocument();
  rerender(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['']} errors={{}} />);
  await waitFor(() => expect(screen.getByRole('button', { name: '展开docs' })).toBeInTheDocument());
});

test('根加载时显示加载状态', () => {
  renderPanel({ resources: [], rootReady: false, loadingPaths: [''], loadedPaths: [] });
  expect(screen.getByRole('status')).toHaveTextContent('正在加载资源');
  expect(screen.queryByText('工作区为空')).not.toBeInTheDocument();
});

test('已选目录删除并刷新后，新建目录目标回到根目录', async () => {
  const create = jest.fn().mockResolvedValue(undefined);
  const props = { resources, editable: true, onCreateDirectory: create, onDelete: jest.fn(), onUpload: jest.fn(), onPreview: jest.fn(), onDownload: jest.fn(), onCopyPath: jest.fn(), onLoadDirectory: jest.fn().mockResolvedValue(undefined) };
  const { rerender } = render(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['', 'docs']} errors={{}} />);
  clickDocsName();
  rerender(<ResourcePanel {...props} resources={[]} loadingPaths={[]} loadedPaths={['']} errors={{}} />);
  fireEvent.click(screen.getByRole('button', { name: '新建目录' }));
  fireEvent.change(screen.getByPlaceholderText('输入目录名称'), { target: { value: 'fresh' } });
  fireEvent.click(screen.getByRole('button', { name: '创建' }));
  await waitFor(() => expect(create).toHaveBeenCalledWith('fresh'));
});

test('根刷新后未重载的嵌套目录不被误判为已删除', async () => {
  const create = jest.fn().mockResolvedValue(undefined);
  const props = { resources, editable: true, onCreateDirectory: create, onDelete: jest.fn(), onUpload: jest.fn(), onPreview: jest.fn(), onDownload: jest.fn(), onCopyPath: jest.fn(), onLoadDirectory: jest.fn().mockResolvedValue(undefined) };
  const { rerender } = render(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['', 'docs', 'docs/guide']} errors={{}} />);
  clickDocsName();
  fireEvent.click(screen.getByRole('button', { name: '展开guide' }));
  rerender(<ResourcePanel {...props} resources={[resources[0]]} loadingPaths={[]} loadedPaths={['']} errors={{}} />);
  fireEvent.click(screen.getByRole('button', { name: '新建目录' }));
  fireEvent.change(screen.getByPlaceholderText('输入目录名称'), { target: { value: 'fresh' } });
  fireEvent.click(screen.getByRole('button', { name: '创建' }));
  await waitFor(() => expect(create).toHaveBeenCalledWith('docs/guide/fresh'));
});

test('文件选择期间上传目标被确认删除时不转投根目录', () => {
  const upload = jest.fn().mockResolvedValue(undefined);
  const props = { resources, editable: true, onCreateDirectory: jest.fn(), onDelete: jest.fn(), onUpload: upload, onPreview: jest.fn(), onDownload: jest.fn(), onCopyPath: jest.fn(), onLoadDirectory: jest.fn() };
  const { rerender } = render(<ResourcePanel {...props} loadingPaths={[]} loadedPaths={['']} errors={{}} />);
  fireEvent.click(screen.getByRole('button', { name: '向docs添加文件' }));
  rerender(<ResourcePanel {...props} resources={[]} loadingPaths={[]} loadedPaths={['']} errors={{}} />);
  fireEvent.change(screen.getByLabelText('资源文件选择'), { target: { files: [new File(['x'], 'x.txt')] } });
  expect(upload).not.toHaveBeenCalled();
});
